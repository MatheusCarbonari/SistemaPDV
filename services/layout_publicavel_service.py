"""Contrato fail-closed do layout publicável versionado do Sistema-PDV."""

from __future__ import annotations

from base64 import b32encode
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from typing import Iterable


CONTRATO_SELETOR_VERSAO = 1
CONTRATO_INTEGRIDADE_PAYLOAD_VERSAO = 1
NOME_SELETOR_VERSAO = "active-version.json"
NOME_INTEGRIDADE_PAYLOAD = "payload-integrity.json"
NOME_EXECUTAVEL_PAYLOAD = "Sistema-PDV.exe"
TAMANHO_MAXIMO_SELETOR = 32 * 1024
TAMANHO_MAXIMO_INTEGRIDADE = 8 * 1024 * 1024
MAXIMO_ARQUIVOS_PAYLOAD = 20_000

_IDENTIFICADOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
# Preserva o limite do par que cabia no identificador original de 128 caracteres.
_LIMITE_COMPONENTES_VERSAO = 126
_HASH_SHA256 = re.compile(r"[0-9a-f]{64}")
_CARACTERES_PROIBIDOS = frozenset('<>:"\\|?*')
_DISPOSITIVOS_WINDOWS = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{numero}" for numero in range(1, 10)),
    *(f"lpt{numero}" for numero in range(1, 10)),
}


class LayoutPublicavelError(RuntimeError):
    pass


class SeletorVersaoInvalidoError(LayoutPublicavelError):
    pass


class IntegridadePayloadError(LayoutPublicavelError):
    pass


@dataclass(frozen=True, slots=True)
class SelecaoPayload:
    identificador_versao: str
    pacote_id: str
    build_id: str
    raiz_payload: Path
    executavel: Path
    caminho_integridade: Path
    sha256_integridade: str


def criar_identificador_versao(versao: str, build_id: str) -> str:
    """Codifica o par sem ambiguidades, inclusive no Windows sem distinção de caixa."""
    if not _identificador_valido(versao) or not _identificador_valido(build_id):
        raise ValueError("Versão ou build inválido para o layout publicável.")
    if len(versao) + len(build_id) > _LIMITE_COMPONENTES_VERSAO:
        raise ValueError("O identificador da versão excede o contrato permitido.")
    codificado = b32encode(f"{versao}:{build_id}".encode("ascii"))
    return "v1-" + codificado.decode("ascii").rstrip("=").lower()


def serializar_json_canonico(documento: object) -> bytes:
    return json.dumps(
        documento,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def criar_documento_integridade(
    raiz_payload: str | Path,
    *,
    produto_id: str,
    pacote_id: str,
    versao_aplicativo: str,
    build_id: str,
) -> dict:
    identificador_versao = criar_identificador_versao(versao_aplicativo, build_id)
    raiz = _validar_diretorio_real(Path(raiz_payload), IntegridadePayloadError)
    arquivos = list(_inventariar_payload(raiz))
    if not arquivos or not any(
        item["path"] == NOME_EXECUTAVEL_PAYLOAD for item in arquivos
    ):
        raise IntegridadePayloadError("O payload não contém o executável principal.")
    return {
        "contract_version": CONTRATO_INTEGRIDADE_PAYLOAD_VERSAO,
        "product_id": produto_id,
        "package_id": _exigir_identificador(pacote_id, "pacote"),
        "application_version": versao_aplicativo,
        "build_id": build_id,
        "version_id": identificador_versao,
        "files": arquivos,
    }


def validar_seletor_ativo(
    raiz_instalacao: str | Path,
    *,
    produto_id: str,
    ambiente: str,
    ambiente_id: str,
    instalacao_id: str,
    executavel_esperado: str | Path | None = None,
) -> SelecaoPayload:
    raiz = _validar_diretorio_real(
        Path(raiz_instalacao), SeletorVersaoInvalidoError
    )
    documento = _ler_json_canonico(
        raiz / NOME_SELETOR_VERSAO,
        TAMANHO_MAXIMO_SELETOR,
        SeletorVersaoInvalidoError,
    )
    return validar_documento_seletor(
        raiz, documento, produto_id=produto_id, ambiente=ambiente,
        ambiente_id=ambiente_id, instalacao_id=instalacao_id,
        executavel_esperado=executavel_esperado,
    )


def validar_documento_seletor(
    raiz_instalacao: Path,
    documento: object,
    *,
    produto_id: str,
    ambiente: str,
    ambiente_id: str,
    instalacao_id: str,
    executavel_esperado: str | Path | None = None,
) -> SelecaoPayload:
    """Valida também uma cópia administrativa do seletor, sem ativá-la."""
    raiz = _validar_diretorio_real(raiz_instalacao, SeletorVersaoInvalidoError)
    campos = {
        "contract_version",
        "product_id",
        "environment",
        "environment_id",
        "installation_id",
        "version_id",
        "application_version",
        "package_id",
        "build_id",
        "payload_path",
        "executable_path",
        "integrity_path",
        "integrity_sha256",
    }
    if (
        not isinstance(documento, dict)
        or set(documento) != campos
        or type(documento.get("contract_version")) is not int
        or documento.get("contract_version") != CONTRATO_SELETOR_VERSAO
    ):
        raise SeletorVersaoInvalidoError("A estrutura do seletor ativo é inválida.")
    if (
        documento.get("product_id") != produto_id
        or documento.get("environment") != ambiente
        or documento.get("environment_id") != ambiente_id
        or documento.get("installation_id") != instalacao_id
    ):
        raise SeletorVersaoInvalidoError(
            "O seletor ativo diverge da identidade comercial."
        )
    versao_aplicativo = _exigir_identificador_seletor(documento["application_version"])
    pacote_id = _exigir_identificador_seletor(documento.get("package_id"))
    build_id = _exigir_identificador_seletor(documento.get("build_id"))
    try:
        versao_id = criar_identificador_versao(versao_aplicativo, build_id)
    except ValueError as erro:
        raise SeletorVersaoInvalidoError("O par de versão e build é inválido.") from erro
    if documento["version_id"] != versao_id:
        raise SeletorVersaoInvalidoError("O identificador diverge da versão e do build.")
    caminho_payload = _exigir_relativo(
        documento.get("payload_path"), componentes=("versions", versao_id)
    )
    caminho_executavel = _exigir_relativo(
        documento.get("executable_path"),
        componentes=("versions", versao_id, NOME_EXECUTAVEL_PAYLOAD),
    )
    caminho_integridade = _exigir_relativo(
        documento.get("integrity_path"),
        componentes=("maintenance", "integrity", f"{versao_id}.json"),
    )
    sha_integridade = documento.get("integrity_sha256")
    if not isinstance(sha_integridade, str) or not _HASH_SHA256.fullmatch(
        sha_integridade
    ):
        raise SeletorVersaoInvalidoError("A referência de integridade é inválida.")

    raiz_payload = _resolver_filho_real(raiz, caminho_payload, diretorio=True)
    executavel = _resolver_filho_real(raiz, caminho_executavel, diretorio=False)
    integridade = _resolver_filho_real(raiz, caminho_integridade, diretorio=False)
    if _calcular_sha256(integridade) != sha_integridade:
        raise IntegridadePayloadError("A referência protegida de integridade diverge.")
    documento_integridade = _ler_json_canonico(
        integridade, TAMANHO_MAXIMO_INTEGRIDADE, IntegridadePayloadError
    )
    _validar_documento_integridade(
        documento_integridade,
        raiz_payload,
        produto_id=produto_id,
        pacote_id=pacote_id,
        versao_aplicativo=versao_aplicativo,
        build_id=build_id,
        identificador_versao=versao_id,
    )
    if executavel_esperado is not None and not _caminhos_equivalentes(
        executavel, Path(executavel_esperado)
    ):
        raise SeletorVersaoInvalidoError(
            "O processo não corresponde ao payload selecionado."
        )
    return SelecaoPayload(
        versao_id,
        pacote_id,
        build_id,
        raiz_payload,
        executavel,
        integridade,
        sha_integridade,
    )


def validar_integridade_payload(
    raiz_payload: str | Path,
    caminho_integridade: str | Path,
    *,
    produto_id: str,
) -> dict:
    """Reabre o inventário canônico e comprova integralmente o payload."""
    raiz = _validar_diretorio_real(Path(raiz_payload), IntegridadePayloadError)
    caminho = Path(caminho_integridade)
    documento = _ler_json_canonico(
        caminho, TAMANHO_MAXIMO_INTEGRIDADE, IntegridadePayloadError
    )
    if not isinstance(documento, dict):
        raise IntegridadePayloadError("O contrato de integridade é inválido.")
    try:
        pacote_id = _exigir_identificador(documento.get("package_id"), "pacote")
        versao_aplicativo = _exigir_identificador(
            documento.get("application_version"), "versão do aplicativo"
        )
        build_id = _exigir_identificador(documento.get("build_id"), "build")
        versao_id = criar_identificador_versao(versao_aplicativo, build_id)
    except ValueError as erro:
        raise IntegridadePayloadError(
            "O contrato de integridade contém identificador inválido."
        ) from erro
    _validar_documento_integridade(
        documento,
        raiz,
        produto_id=produto_id,
        pacote_id=pacote_id,
        versao_aplicativo=versao_aplicativo,
        build_id=build_id,
        identificador_versao=versao_id,
    )
    return documento


def _validar_documento_integridade(
    documento: object,
    raiz_payload: Path,
    *,
    produto_id: str,
    pacote_id: str,
    versao_aplicativo: str,
    build_id: str,
    identificador_versao: str,
) -> None:
    if (
        not isinstance(documento, dict)
        or set(documento)
        != {
            "contract_version",
            "product_id",
            "package_id",
            "application_version",
            "build_id",
            "version_id",
            "files",
        }
        or type(documento.get("contract_version")) is not int
        or documento.get("contract_version")
        != CONTRATO_INTEGRIDADE_PAYLOAD_VERSAO
        or documento.get("product_id") != produto_id
        or documento.get("package_id") != pacote_id
        or documento.get("application_version") != versao_aplicativo
        or documento.get("build_id") != build_id
        or documento.get("version_id") != identificador_versao
    ):
        raise IntegridadePayloadError("O contrato de integridade diverge do seletor.")
    declarados = documento.get("files")
    if not isinstance(declarados, list) or not declarados:
        raise IntegridadePayloadError("O inventário protegido é inválido.")
    observados = list(_inventariar_payload(raiz_payload))
    if declarados != observados:
        raise IntegridadePayloadError("O payload selecionado diverge do inventário.")


def _inventariar_payload(raiz: Path) -> Iterable[dict]:
    itens: list[dict] = []
    pendentes = [raiz]
    while pendentes:
        diretorio = pendentes.pop()
        _exigir_entrada_regular(diretorio, diretorio=True)
        try:
            entradas = sorted(
                os.scandir(diretorio), key=lambda item: item.name.casefold()
            )
        except OSError as erro:
            raise IntegridadePayloadError("O payload não pôde ser enumerado.") from erro
        for entrada in entradas:
            caminho = Path(entrada.path)
            estado = _exigir_entrada_regular(
                caminho, diretorio=entrada.is_dir(follow_symlinks=False)
            )
            if stat.S_ISDIR(estado.st_mode):
                pendentes.append(caminho)
            elif stat.S_ISREG(estado.st_mode):
                relativo = caminho.relative_to(raiz).as_posix()
                _validar_relativo_generico(relativo)
                itens.append(
                    {
                        "path": relativo,
                        "size": estado.st_size,
                        "sha256": _calcular_sha256(caminho),
                    }
                )
                if len(itens) > MAXIMO_ARQUIVOS_PAYLOAD:
                    raise IntegridadePayloadError("O payload excede o limite de arquivos.")
            else:
                raise IntegridadePayloadError("O payload contém entrada especial.")
    yield from sorted(itens, key=lambda item: item["path"].casefold())


def _ler_json_canonico(caminho: Path, limite: int, tipo_erro: type[LayoutPublicavelError]):
    try:
        estado = _exigir_entrada_regular(caminho, diretorio=False)
        if estado.st_size > limite:
            raise OSError
        conteudo = caminho.read_bytes()
        documento = json.loads(conteudo, object_pairs_hook=_sem_chaves_duplicadas)
        if conteudo != serializar_json_canonico(documento) + b"\n":
            raise ValueError
    except (
        OSError,
        UnicodeError,
        json.JSONDecodeError,
        ValueError,
        RecursionError,
        LayoutPublicavelError,
    ) as erro:
        raise tipo_erro("O documento do layout está ausente ou não é canônico.") from erro
    return documento


def _resolver_filho_real(raiz: Path, relativo: PurePosixPath, *, diretorio: bool) -> Path:
    atual = raiz
    for indice, componente in enumerate(relativo.parts):
        atual = atual / componente
        _exigir_entrada_regular(
            atual, diretorio=diretorio if indice == len(relativo.parts) - 1 else True
        )
    resolvido = atual.resolve(strict=True)
    if not resolvido.is_relative_to(raiz):
        raise SeletorVersaoInvalidoError("O seletor redireciona para fora da instalação.")
    return resolvido


def _validar_diretorio_real(caminho: Path, tipo_erro: type[LayoutPublicavelError]) -> Path:
    try:
        _exigir_entrada_regular(caminho, diretorio=True)
        return caminho.resolve(strict=True)
    except (OSError, RuntimeError, LayoutPublicavelError) as erro:
        raise tipo_erro("A raiz do layout não é confiável.") from erro


def _exigir_entrada_regular(caminho: Path, *, diretorio: bool) -> os.stat_result:
    try:
        estado = os.lstat(caminho)
        atributos = getattr(estado, "st_file_attributes", 0)
        invalido = (
            stat.S_ISLNK(estado.st_mode)
            or bool(atributos & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
            or (hasattr(caminho, "is_junction") and caminho.is_junction())
            or (not diretorio and estado.st_nlink != 1)
            or (diretorio and not stat.S_ISDIR(estado.st_mode))
            or (not diretorio and not stat.S_ISREG(estado.st_mode))
        )
        if invalido:
            raise OSError
        return estado
    except OSError as erro:
        raise IntegridadePayloadError(
            "O layout contém link, reparse point ou entrada incompatível."
        ) from erro


def _exigir_relativo(valor: object, *, componentes: tuple[str, ...]) -> PurePosixPath:
    if not isinstance(valor, str):
        raise SeletorVersaoInvalidoError("O seletor contém caminho inválido.")
    caminho = PurePosixPath(valor)
    _validar_relativo_generico(valor)
    if caminho.parts != componentes:
        raise SeletorVersaoInvalidoError("O seletor contém caminho não autorizado.")
    return caminho


def _validar_relativo_generico(valor: str) -> None:
    caminho = PurePosixPath(valor)
    if (
        not valor
        or "\\" in valor
        or ":" in valor
        or caminho.is_absolute()
        or caminho.as_posix() != valor
        or any(parte in {"", ".", ".."} for parte in caminho.parts)
    ):
        raise IntegridadePayloadError("O layout contém caminho relativo inválido.")
    for parte in caminho.parts:
        base = parte.split(".", 1)[0].rstrip(" ").casefold()
        if (
            parte.endswith((".", " "))
            or base in _DISPOSITIVOS_WINDOWS
            or any(caractere in _CARACTERES_PROIBIDOS for caractere in parte)
        ):
            raise IntegridadePayloadError("O layout contém nome inválido no Windows.")


def _exigir_identificador_seletor(valor: object) -> str:
    try:
        return _exigir_identificador(valor, "seletor")
    except ValueError as erro:
        raise SeletorVersaoInvalidoError("O seletor contém identificador inválido.") from erro


def _exigir_identificador(valor: object, descricao: str) -> str:
    if not _identificador_valido(valor):
        raise ValueError(f"O identificador de {descricao} é inválido.")
    return valor


def _identificador_valido(valor: object) -> bool:
    return isinstance(valor, str) and bool(_IDENTIFICADOR.fullmatch(valor))


def _calcular_sha256(caminho: Path) -> str:
    resumo = hashlib.sha256()
    try:
        with caminho.open("rb") as arquivo:
            while bloco := arquivo.read(1024 * 1024):
                resumo.update(bloco)
    except OSError as erro:
        raise IntegridadePayloadError("Um arquivo do layout não pôde ser lido.") from erro
    return resumo.hexdigest()


def _sem_chaves_duplicadas(pares):
    resultado = {}
    for chave, valor in pares:
        if chave in resultado:
            raise ValueError("Campo JSON duplicado.")
        resultado[chave] = valor
    return resultado


def _caminhos_equivalentes(a: Path, b: Path) -> bool:
    try:
        return os.path.normcase(str(a.resolve(strict=True))) == os.path.normcase(
            str(b.resolve(strict=True))
        )
    except OSError:
        return False
