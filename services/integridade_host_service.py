"""Inventário separado do host estável. O pin vem da cadeia confiável de instalação."""

import hashlib
import re
from pathlib import Path

from services.contexto_instalacao_service import NOME_LANCADOR_GRAFICO, PRODUTO_ID
from services.layout_publicavel_service import (
    MAXIMO_ARQUIVOS_PAYLOAD,
    TAMANHO_MAXIMO_INTEGRIDADE,
    IntegridadePayloadError,
    _calcular_sha256,
    _exigir_entrada_regular,
    _inventariar_payload,
    _ler_json_canonico,
    serializar_json_canonico,
)

NOME_INVENTARIO_HOST = "maintenance-host-integrity.json"
NOME_EXECUTAVEL_HOST = "Sistema-PDV-Maintenance.exe"


def inventariar_host(raiz: Path) -> dict:
    _exigir_entrada_regular(raiz, diretorio=True)
    runtime = raiz / "_internal"
    _exigir_entrada_regular(runtime, diretorio=True)
    _exigir_entrada_regular(raiz / NOME_EXECUTAVEL_HOST, diretorio=False)
    if {item.name for item in raiz.iterdir()} != {"_internal", NOME_EXECUTAVEL_HOST}:
        raise IntegridadePayloadError("A distribuição do host contém entrada inesperada.")
    return _documento_host(runtime, list(_inventariar_payload(raiz)))


def _documento_host(runtime, arquivos):
    if (not 2 <= len(arquivos) <= MAXIMO_ARQUIVOS_PAYLOAD
            or len({item["path"].casefold() for item in arquivos}) != len(arquivos)):
        raise IntegridadePayloadError("O runtime do host está vazio ou tem caminhos ambíguos.")
    for pasta in runtime.rglob("*"):
        if pasta.is_dir() and not any(pasta.iterdir()):
            raise IntegridadePayloadError("O runtime do host contém diretório vazio.")
    return {"contract_version": 1, "files": arquivos, "product_id": PRODUTO_ID}


def validar_integridade_host(raiz: Path, inventario: Path, sha256_confiavel: str) -> None:
    dados = _inventario_autenticado(inventario, sha256_confiavel)
    _comparar_inventario(dados, inventariar_host(raiz))


def _inventario_autenticado(inventario, sha256_confiavel):
    if not re.fullmatch(r"[0-9a-f]{64}", sha256_confiavel) or sha256_confiavel == "0" * 64:
        raise IntegridadePayloadError("O inventário do host carece de pin confiável.")
    documento = _ler_json_canonico(inventario, TAMANHO_MAXIMO_INTEGRIDADE, IntegridadePayloadError)
    dados = serializar_json_canonico(documento) + b"\n"
    if hashlib.sha256(dados).hexdigest() != sha256_confiavel:
        raise IntegridadePayloadError("O inventário do host diverge do pin confiável.")
    return dados


def _comparar_inventario(dados, observado):
    if dados != serializar_json_canonico(observado) + b"\n":
        raise IntegridadePayloadError("A árvore do host diverge do inventário autenticado.")


def validar_integridade_host_instalado(raiz: Path, sha256_confiavel: str) -> None:
    """Verifica a árvore estável e permite apenas as entradas laterais do Setup."""
    _exigir_entrada_regular(raiz, diretorio=True)
    runtime = raiz / "_internal"
    executavel = raiz / NOME_EXECUTAVEL_HOST
    inventario = raiz / NOME_INVENTARIO_HOST
    nomes = {item.name for item in raiz.iterdir()}
    obrigatorios = {runtime.name, executavel.name, inventario.name}
    if not obrigatorios <= nomes <= obrigatorios | {"integrity"}:
        raise IntegridadePayloadError("O host instalado contém entradas incompatíveis.")
    if "integrity" in nomes:
        _exigir_entrada_regular(raiz / "integrity", diretorio=True)
    dados = _inventario_autenticado(inventario, sha256_confiavel)
    fisico = _exigir_entrada_regular(executavel, diretorio=False)
    arquivos = [
        {"path": "_internal/" + item["path"], "size": item["size"], "sha256": item["sha256"]}
        for item in _inventariar_payload(runtime)
    ]
    arquivos.append({"path": executavel.name, "size": fisico.st_size, "sha256": _calcular_sha256(executavel)})
    arquivos.sort(key=lambda item: item["path"].casefold())
    _comparar_inventario(dados, _documento_host(runtime, arquivos))

NOME_RUNTIME_LANCADOR_GRAFICO = "_graphic-trust-runtime"
NOME_INVENTARIO_LANCADOR_GRAFICO = "graphic-trust-launcher-integrity.json"


def inventariar_lancador_grafico(raiz: Path) -> dict:
    return _inventariar_lancador_grafico(raiz, instalado=False, com_manifesto=False)


def _inventariar_lancador_grafico(raiz: Path, *, instalado: bool, com_manifesto: bool) -> dict:
    _exigir_entrada_regular(raiz, diretorio=True)
    exe = raiz / NOME_LANCADOR_GRAFICO
    runtime = raiz / NOME_RUNTIME_LANCADOR_GRAFICO
    nomes = {exe.name, runtime.name}
    if com_manifesto:
        nomes.add(NOME_INVENTARIO_LANCADOR_GRAFICO)
        _exigir_entrada_regular(raiz / NOME_INVENTARIO_LANCADOR_GRAFICO, diretorio=False)
    if instalado:
        nomes.add("provision_installation.ps1")
        _exigir_entrada_regular(raiz / "provision_installation.ps1", diretorio=False)
    if {item.name for item in raiz.iterdir()} != nomes:
        raise IntegridadePayloadError("A árvore do lançador gráfico contém entrada inesperada.")
    modo = _exigir_entrada_regular(exe, diretorio=False)
    arquivos = [
        {"path": runtime.name + "/" + item["path"], "size": item["size"], "sha256": item["sha256"]}
        for item in _inventariar_payload(runtime)
    ]
    arquivos.append({"path": exe.name, "size": modo.st_size, "sha256": _calcular_sha256(exe)})
    arquivos.sort(key=lambda item: item["path"].casefold())
    return _documento_host(runtime, arquivos)


def validar_integridade_lancador_grafico(
    raiz: Path, inventario: Path, pin: str, *, instalado: bool = False,
) -> None:
    _comparar_inventario(
        _inventario_autenticado(inventario, pin),
        _inventariar_lancador_grafico(raiz, instalado=instalado, com_manifesto=True),
    )
