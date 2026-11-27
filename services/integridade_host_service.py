"""Inventário separado do host estável. O pin vem da cadeia confiável de instalação."""

import hashlib
import re
from pathlib import Path

from services.contexto_instalacao_service import PRODUTO_ID
from services.layout_publicavel_service import (
    IntegridadePayloadError, TAMANHO_MAXIMO_INTEGRIDADE, _exigir_entrada_regular,
    _inventariar_payload, _ler_json_canonico, serializar_json_canonico,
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
    arquivos = list(_inventariar_payload(raiz))
    if len(arquivos) < 2 or len({item["path"].casefold() for item in arquivos}) != len(arquivos):
        raise IntegridadePayloadError("O runtime do host está vazio ou tem caminhos ambíguos.")
    for pasta in raiz.rglob("*"):
        if pasta.is_dir() and not any(pasta.iterdir()):
            raise IntegridadePayloadError("O runtime do host contém diretório vazio.")
    return {"contract_version": 1, "files": arquivos, "product_id": PRODUTO_ID}


def validar_integridade_host(raiz: Path, inventario: Path, sha256_confiavel: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", sha256_confiavel) or sha256_confiavel == "0" * 64:
        raise IntegridadePayloadError("O inventário do host carece de pin confiável.")
    documento = _ler_json_canonico(inventario, TAMANHO_MAXIMO_INTEGRIDADE, IntegridadePayloadError)
    dados = serializar_json_canonico(documento) + b"\n"
    if hashlib.sha256(dados).hexdigest() != sha256_confiavel:
        raise IntegridadePayloadError("O inventário do host diverge do pin confiável.")
    if dados != serializar_json_canonico(inventariar_host(raiz)) + b"\n":
        raise IntegridadePayloadError("A árvore do host diverge do inventário autenticado.")
