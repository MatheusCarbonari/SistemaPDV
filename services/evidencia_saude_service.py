"""Contratos documentais e persistência exclusiva da etapa de saúde T60."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import asdict, dataclass, fields, is_dataclass
from datetime import datetime
from enum import Enum
from functools import lru_cache
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sys
from typing import get_type_hints
from uuid import UUID, uuid4

from services.contexto_instalacao_service import AMBIENTE_HOMOLOGACAO_ID, AMBIENTE_PRODUCAO_ID, PRODUTO_ID
from services.layout_publicavel_service import (
    LayoutPublicavelError,
    _exigir_entrada_regular,
    _sem_chaves_duplicadas,
    criar_identificador_versao,
)
from services.publicacao_aplicacao_service import bytes_documento, gravar_novo, sincronizar_volume_windows


VERSAO_CONTRATO_SAUDE = 1
VERSAO_CONTRATO_POLITICA = 1
VERSAO_PROTOCOLO_EXECUCAO = 1
NOME_DIRETORIO_SAUDE = "health"
NOME_TENTATIVA = "health-attempt.json"
NOME_EXECUCAO = "health-run.json"
NOME_EVIDENCIA = "health-evidence.json"
NOME_FALHA = "health-failure.json"
_HASH = re.compile(r"[0-9a-f]{64}")
_IDENTIFICADOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_TEMPORARIO = re.compile(r"\.health-(?:attempt|run|evidence|failure)\.json\.[0-9a-f]{32}\.tmp")
_AMBIENTES = {"PRODUCAO": AMBIENTE_PRODUCAO_ID, "HOMOLOGACAO": AMBIENTE_HOMOLOGACAO_ID}


class ContratoSaudeError(ValueError):
    """Documento ou vínculo fora do contrato da etapa de saúde."""


@dataclass(frozen=True, slots=True)
class PoliticaSaude:
    contract_version: int
    policy_id: str
    qt_platform: str
    required_checks: tuple[str, ...]


_VERIFICACOES_COMUNS = ("extensoes_nativas", "pyinstaller", "schema", "sqlite_memoria")
POLITICA_TECNICA_OFFSCREEN = PoliticaSaude(
    VERSAO_CONTRATO_POLITICA, "tecnica-offscreen", "offscreen",
    tuple(sorted((*_VERIFICACOES_COMUNS, "qt_offscreen"))),
)
POLITICA_INTERFACE_QWINDOWS = PoliticaSaude(
    VERSAO_CONTRATO_POLITICA, "interface-qwindows", "qwindows",
    tuple(sorted((*_VERIFICACOES_COMUNS, "qt_qwindows"))),
)
_POLITICAS = (POLITICA_TECNICA_OFFSCREEN, POLITICA_INTERFACE_QWINDOWS)


@dataclass(frozen=True, slots=True)
class IdentidadeImagemSaude:
    sha256: str
    device_id: int
    file_id: int
    size: int


@dataclass(frozen=True, slots=True)
class VinculoPublicacaoSaude:
    operation_id: str
    product_id: str
    environment: str
    environment_id: str
    installation_id: str
    package_id: str
    build_id: str
    application_version: str
    version_id: str
    package_manifest_sha256: str
    package_signature_sha256: str
    selector_sha256: str
    inventory_sha256: str
    publication_evidence_sha256: str
    publication_event_sequence: int
    publication_event_sha256: str
    schema_version: int
    schema_contract_sha256: str
    image: IdentidadeImagemSaude


@dataclass(frozen=True, slots=True)
class ReferenciaTentativaSaude:
    operation_id: str
    installation_id: str
    attempt_id: str
    attempt_sha256: str


@dataclass(frozen=True, slots=True)
class IdentidadeProcessoSaude:
    pid: int
    creation_time: int


@dataclass(frozen=True, slots=True)
class TentativaSaude:
    contract_version: int
    publication: VinculoPublicacaoSaude
    attempt_id: str
    nonce_sha256: str
    policy: PoliticaSaude
    recorded_at_utc: str


@dataclass(frozen=True, slots=True)
class ExecucaoSaude:
    contract_version: int
    attempt: ReferenciaTentativaSaude
    nonce_sha256: str
    policy: PoliticaSaude
    protocol_version: int
    image: IdentidadeImagemSaude
    supervisor: IdentidadeProcessoSaude
    process: IdentidadeProcessoSaude
    checks: tuple[str, ...]
    qt_platform: str
    exit_code: int
    job_empty: bool
    started_at_utc: str
    finished_at_utc: str


@dataclass(frozen=True, slots=True)
class EvidenciaSaude:
    contract_version: int
    attempt: ReferenciaTentativaSaude
    run_sha256: str
    policy: PoliticaSaude
    validated_at_utc: str


@dataclass(frozen=True, slots=True)
class FalhaSaude:
    contract_version: int
    attempt: ReferenciaTentativaSaude
    run_sha256: str | None
    stage: str
    error_code: str
    recorded_at_utc: str


DocumentoSaude = TentativaSaude | ExecucaoSaude | EvidenciaSaude | FalhaSaude
_CONTRATOS = {
    NOME_TENTATIVA: (TentativaSaude, 16 * 1024),
    NOME_EXECUCAO: (ExecucaoSaude, 8 * 1024),
    NOME_EVIDENCIA: (EvidenciaSaude, 4 * 1024),
    NOME_FALHA: (FalhaSaude, 4 * 1024),
}
_NOMES_POR_MODELO = {modelo: nome for nome, (modelo, _) in _CONTRATOS.items()}
_FALHAS_POR_ETAPA = {
    "BEFORE_EXECUTION": frozenset({"PRECONDITION_FAILED", "ABORTED", "IO_ERROR"}),
    "EXECUTION": frozenset({"TIMEOUT", "ISOLATION_FAILED", "INTERRUPTED", "RESPONSE_REJECTED", "ABORTED", "IO_ERROR"}),
    "AFTER_EXECUTION": frozenset({"PUBLICATION_CHANGED", "VALIDATION_FAILED", "INTERRUPTED", "IO_ERROR"}),
    "EVIDENCE_PERSISTENCE": frozenset({"IO_ERROR", "INTERRUPTED", "VALIDATION_FAILED"}),
}


class SituacaoDocumentalSaude(str, Enum):
    AUSENTE = "AUSENTE"
    TENTATIVA_INCOMPLETA = "TENTATIVA_INCOMPLETA"
    TENTATIVA_SEM_EXECUCAO = "TENTATIVA_SEM_EXECUCAO"
    EXECUCAO_SEM_EVIDENCIA = "EXECUCAO_SEM_EVIDENCIA"
    EVIDENCIA_INTEGRA = "EVIDENCIA_INTEGRA"
    FALHA_REGISTRADA = "FALHA_REGISTRADA"
    INCOMPATIVEL = "INCOMPATIVEL"


@dataclass(frozen=True, slots=True)
class InspecaoDocumentalSaude:
    """Observação do conteúdo. Não constitui recibo de sincronização."""

    situacao: SituacaoDocumentalSaude
    tentativa: TentativaSaude | None = None
    execucao: ExecucaoSaude | None = None
    evidencia: EvidenciaSaude | None = None
    falha: FalhaSaude | None = None


class EtapaPersistenciaSaude(str, Enum):
    VALIDACAO = "VALIDACAO"
    RESERVA = "RESERVA"
    ESCRITA = "ESCRITA"
    PUBLICACAO = "PUBLICACAO"
    SINCRONIZACAO = "SINCRONIZACAO"
    RELEITURA = "RELEITURA"


@dataclass(frozen=True, slots=True)
class ResultadoPersistenciaSaude:
    comprovada: bool
    etapa: EtapaPersistenciaSaude
    sha256: str | None = None


@lru_cache
def _campos(modelo):
    return get_type_hints(modelo)


def _converter_valor(valor, tipo):
    if tipo == (str | None) and (valor is None or type(valor) is str):
        return valor
    if tipo == tuple[str, ...] and type(valor) is list and all(type(item) is str for item in valor):
        return tuple(valor)
    if tipo in (str, int, bool) and type(valor) is tipo:
        return valor
    if is_dataclass(tipo) and type(valor) is dict:
        return _converter_documento(valor, tipo)
    raise ContratoSaudeError("Um campo possui tipo incompatível com o contrato de saúde.")


def _converter_documento(documento, modelo):
    tipos = _campos(modelo)
    if type(documento) is not dict or documento.keys() != tipos.keys():
        raise ContratoSaudeError("O documento possui campos ausentes ou inesperados.")
    return modelo(**{campo: _converter_valor(documento[campo], tipo) for campo, tipo in tipos.items()})


def _uuid_valido(valor: str) -> bool:
    try:
        uuid = UUID(valor)
        return str(uuid) == valor and uuid.int != 0
    except ValueError:
        return False


def _instante(valor: str) -> datetime:
    try:
        instante = datetime.fromisoformat(valor)
        if not valor.endswith("+00:00") or instante.isoformat() != valor:
            raise ValueError
        return instante
    except ValueError as erro:
        raise ContratoSaudeError("Instante UTC fora do formato canônico.") from erro


def _validar_imagem(imagem: IdentidadeImagemSaude) -> None:
    if not _HASH.fullmatch(imagem.sha256) or not (
        0 <= imagem.device_id < 2**64 and 0 < imagem.file_id < 2**128 and 0 < imagem.size < 2**63
    ):
        raise ContratoSaudeError("Identidade física da imagem inválida.")


def _validar_publicacao(publicacao: VinculoPublicacaoSaude) -> None:
    if (
        not all(_uuid_valido(valor) for valor in (publicacao.operation_id, publicacao.installation_id))
        or publicacao.product_id != PRODUTO_ID
        or _AMBIENTES.get(publicacao.environment) != publicacao.environment_id
        or not _IDENTIFICADOR.fullmatch(publicacao.package_id)
        or not 0 < publicacao.publication_event_sequence < 2**63
        or not 0 < publicacao.schema_version < 2**31
        or any(not _HASH.fullmatch(getattr(publicacao, campo.name))
               for campo in fields(publicacao) if campo.name.endswith("_sha256"))
    ):
        raise ContratoSaudeError("O vínculo com a publicação é inválido.")
    try:
        versao = criar_identificador_versao(publicacao.application_version, publicacao.build_id)
    except ValueError as erro:
        raise ContratoSaudeError("Versão ou build incompatível com o seletor.") from erro
    if publicacao.version_id != versao:
        raise ContratoSaudeError("Identificador de versão divergente do seletor.")
    _validar_imagem(publicacao.image)


def _validar_conteudo(documento: DocumentoSaude) -> None:
    if documento.contract_version != VERSAO_CONTRATO_SAUDE:
        raise ContratoSaudeError("Versão do contrato de saúde desconhecida.")
    if not isinstance(documento, FalhaSaude) and documento.policy not in _POLITICAS:
        raise ContratoSaudeError("Política de saúde desconhecida ou modificada.")
    if isinstance(documento, TentativaSaude):
        _validar_publicacao(documento.publication)
        if not _uuid_valido(documento.attempt_id) or not _HASH.fullmatch(documento.nonce_sha256):
            raise ContratoSaudeError("A reserva diagnóstica é inválida.")
        _instante(documento.recorded_at_utc)
        return

    referencia = documento.attempt
    if (
        not all(_uuid_valido(valor) for valor in (referencia.operation_id, referencia.installation_id, referencia.attempt_id))
        or not _HASH.fullmatch(referencia.attempt_sha256)
    ):
        raise ContratoSaudeError("A referência à tentativa é inválida.")
    if isinstance(documento, ExecucaoSaude):
        _validar_imagem(documento.image)
        if (
            documento.protocol_version != VERSAO_PROTOCOLO_EXECUCAO
            or not _HASH.fullmatch(documento.nonce_sha256)
            or documento.checks != documento.policy.required_checks
            or documento.qt_platform != documento.policy.qt_platform
            or documento.exit_code != 0 or not documento.job_empty
            or documento.process.pid == documento.supervisor.pid
            or any(not (0 < processo.pid < 2**32 and 0 < processo.creation_time < 2**64)
                   for processo in (documento.process, documento.supervisor))
            or _instante(documento.finished_at_utc) < _instante(documento.started_at_utc)
        ):
            raise ContratoSaudeError("O registro de execução não satisfaz a política declarada.")
    elif isinstance(documento, EvidenciaSaude):
        if not _HASH.fullmatch(documento.run_sha256):
            raise ContratoSaudeError("A evidência carece de hash da execução.")
        _instante(documento.validated_at_utc)
    else:
        if (
            documento.error_code not in _FALHAS_POR_ETAPA.get(documento.stage, ())
            or (documento.run_sha256 is not None and not _HASH.fullmatch(documento.run_sha256))
            or (documento.stage in {"BEFORE_EXECUTION", "EXECUTION"} and documento.run_sha256 is not None)
            or (documento.stage == "EVIDENCE_PERSISTENCE" and documento.run_sha256 is None)
        ):
            raise ContratoSaudeError("Etapa ou código de falha incompatível.")
        _instante(documento.recorded_at_utc)


def desserializar_documento_saude(nome: str, conteudo: bytes) -> DocumentoSaude:
    contrato = _CONTRATOS.get(nome)
    if contrato is None or type(conteudo) is not bytes or not 0 < len(conteudo) <= contrato[1]:
        raise ContratoSaudeError("Nome ou tamanho fora do contrato de saúde.")
    try:
        dados = json.loads(conteudo, object_pairs_hook=_sem_chaves_duplicadas)
        if bytes_documento(dados) != conteudo:
            raise ContratoSaudeError("O JSON de saúde não está em formato canônico.")
        documento = _converter_documento(dados, contrato[0])
        _validar_conteudo(documento)
        return documento
    except ContratoSaudeError:
        raise
    except (ValueError, UnicodeError, RecursionError, TypeError) as erro:
        raise ContratoSaudeError("O documento de saúde é ilegível ou inválido.") from erro


def serializar_documento_saude(documento: DocumentoSaude) -> bytes:
    nome = _NOMES_POR_MODELO.get(type(documento))
    if nome is None:
        raise ContratoSaudeError("Tipo de documento de saúde desconhecido.")
    try:
        conteudo = bytes_documento(asdict(documento))
    except (ValueError, UnicodeError, RecursionError, TypeError) as erro:
        raise ContratoSaudeError("O modelo contém dados que não podem ser serializados.") from erro
    if desserializar_documento_saude(nome, conteudo) != documento:
        raise ContratoSaudeError("O modelo possui tipos incompatíveis com o contrato.")
    return conteudo


def sha256_documento_saude(documento: DocumentoSaude) -> str:
    return hashlib.sha256(serializar_documento_saude(documento)).hexdigest()


def compromisso_nonce_saude(nonce: bytes) -> str:
    """Recebe 32 bytes do chamador e retorna apenas o compromisso."""
    if type(nonce) is not bytes or len(nonce) != 32:
        raise ContratoSaudeError("O nonce deve conter exatamente 32 bytes.")
    return hashlib.sha256(nonce).hexdigest()


def referencia_tentativa_saude(tentativa: TentativaSaude) -> ReferenciaTentativaSaude:
    resumo = sha256_documento_saude(tentativa)
    return ReferenciaTentativaSaude(
        tentativa.publication.operation_id, tentativa.publication.installation_id, tentativa.attempt_id, resumo,
    )


def _validar_execucao(tentativa: TentativaSaude, execucao: ExecucaoSaude) -> None:
    if (
        execucao.attempt != referencia_tentativa_saude(tentativa)
        or execucao.policy != tentativa.policy
        or not hmac.compare_digest(execucao.nonce_sha256, tentativa.nonce_sha256)
        or execucao.image != tentativa.publication.image
        or _instante(execucao.started_at_utc) < _instante(tentativa.recorded_at_utc)
    ):
        raise ContratoSaudeError("A execução diverge da tentativa reservada.")


def validar_nonce_execucao_saude(tentativa: TentativaSaude, execucao: ExecucaoSaude, nonce: bytes) -> None:
    """Verifica o testemunho em memória. A inspeção em disco só compara compromissos."""
    serializar_documento_saude(execucao)
    _validar_execucao(tentativa, execucao)
    if not hmac.compare_digest(compromisso_nonce_saude(nonce), tentativa.nonce_sha256):
        raise ContratoSaudeError("O nonce não corresponde ao compromisso reservado.")


def _classificar_documentos(documentos: dict[str, DocumentoSaude], publicacao: VinculoPublicacaoSaude):
    tentativa = documentos.get(NOME_TENTATIVA)
    execucao = documentos.get(NOME_EXECUCAO)
    evidencia = documentos.get(NOME_EVIDENCIA)
    falha = documentos.get(NOME_FALHA)
    if tentativa is None:
        if documentos:
            raise ContratoSaudeError("Há documento de saúde sem tentativa correspondente.")
        return InspecaoDocumentalSaude(SituacaoDocumentalSaude.TENTATIVA_INCOMPLETA)
    if tentativa.publication != publicacao or (evidencia is not None and falha is not None):
        raise ContratoSaudeError("A publicação diverge ou coexistem evidência e falha.")

    referencia = referencia_tentativa_saude(tentativa)
    inicio = _instante(tentativa.recorded_at_utc)
    hash_execucao = None
    if execucao is not None:
        _validar_execucao(tentativa, execucao)
        inicio = _instante(execucao.finished_at_utc)
        hash_execucao = sha256_documento_saude(execucao)
    if evidencia is not None:
        if (
            evidencia.attempt != referencia or evidencia.policy != tentativa.policy
            or evidencia.run_sha256 != hash_execucao or _instante(evidencia.validated_at_utc) < inicio
        ):
            raise ContratoSaudeError("A evidência diverge da tentativa ou da execução.")
        situacao = SituacaoDocumentalSaude.EVIDENCIA_INTEGRA
    elif falha is not None:
        if (
            falha.attempt != referencia or falha.run_sha256 != hash_execucao
            or _instante(falha.recorded_at_utc) < inicio
        ):
            raise ContratoSaudeError("O registro de falha diverge da cadeia de saúde.")
        situacao = SituacaoDocumentalSaude.FALHA_REGISTRADA
    else:
        situacao = (SituacaoDocumentalSaude.EXECUCAO_SEM_EVIDENCIA if execucao is not None
                    else SituacaoDocumentalSaude.TENTATIVA_SEM_EXECUCAO)
    return InspecaoDocumentalSaude(situacao, tentativa, execucao, evidencia, falha)


def _validar_publicacao_esperada(publicacao: VinculoPublicacaoSaude) -> None:
    if type(publicacao) is not VinculoPublicacaoSaude:
        raise ContratoSaudeError("A inspeção exige a identidade esperada da publicação.")
    _validar_publicacao(_converter_documento(asdict(publicacao), VinculoPublicacaoSaude))


def _diretorio_saude(operacao: Path, publicacao: VinculoPublicacaoSaude) -> Path:
    operacao = Path(operacao).absolute()
    if ".." in operacao.parts or operacao.name != publicacao.operation_id:
        raise ContratoSaudeError("O diretório diverge do UUID da publicação.")
    _diretorio_real(operacao)
    return operacao / NOME_DIRETORIO_SAUDE


def _diretorio_real(diretorio: Path) -> os.stat_result:
    for caminho in reversed(diretorio.parents):
        _exigir_entrada_regular(caminho, diretorio=True)
    return _exigir_entrada_regular(diretorio, diretorio=True)


def _assinatura_arquivo(estado: os.stat_result) -> tuple:
    return estado.st_dev, estado.st_ino, estado.st_nlink, estado.st_size, estado.st_mtime_ns


def _ler_bytes_arquivo(caminho: Path, limite: int) -> bytes:
    anterior = _exigir_entrada_regular(caminho, diretorio=False)
    assinatura = _assinatura_arquivo(anterior)
    if not anterior.st_ino or not 0 < anterior.st_size <= limite:
        raise ContratoSaudeError("Arquivo de saúde fora do limite ou sem identidade física.")
    with caminho.open("rb") as arquivo:
        if _assinatura_arquivo(os.fstat(arquivo.fileno())) != assinatura:
            raise ContratoSaudeError("A entrada física mudou durante a abertura.")
        conteudo = arquivo.read(limite + 1)
        if len(conteudo) != anterior.st_size or _assinatura_arquivo(os.fstat(arquivo.fileno())) != assinatura:
            raise ContratoSaudeError("O documento mudou durante a leitura.")
    if _assinatura_arquivo(_exigir_entrada_regular(caminho, diretorio=False)) != assinatura:
        raise ContratoSaudeError("A entrada física mudou após a leitura.")
    return conteudo


def _ler_conjunto(saude: Path, publicacao: VinculoPublicacaoSaude):
    existentes = [item.name for item in saude.parent.iterdir() if item.name.casefold() == NOME_DIRETORIO_SAUDE]
    if existentes and existentes != [NOME_DIRETORIO_SAUDE]:
        raise ContratoSaudeError("O diretório de saúde possui grafia ambígua.")
    try:
        saude.lstat()
    except FileNotFoundError:
        return InspecaoDocumentalSaude(SituacaoDocumentalSaude.AUSENTE), {}
    diretorio = _diretorio_real(saude)
    nomes = sorted(item.name for item in saude.iterdir())
    documentos = {}
    assinaturas = {}
    temporario = False
    for nome in nomes:
        caminho = saude / nome
        if nome in _CONTRATOS:
            assinaturas[nome] = _assinatura_arquivo(_exigir_entrada_regular(caminho, diretorio=False))
            documentos[nome] = desserializar_documento_saude(nome, _ler_bytes_arquivo(caminho, _CONTRATOS[nome][1]))
        elif _TEMPORARIO.fullmatch(nome):
            assinaturas[nome] = _assinatura_arquivo(_exigir_entrada_regular(caminho, diretorio=False))
            temporario = True
        else:
            raise ContratoSaudeError("Há entrada inesperada no diretório de saúde.")
    if (
        diretorio.st_ino == 0
        or not os.path.samestat(diretorio, _diretorio_real(saude))
        or sorted(item.name for item in saude.iterdir()) != nomes
        or any(_assinatura_arquivo(_exigir_entrada_regular(saude / nome, diretorio=False)) != assinatura
               for nome, assinatura in assinaturas.items())
    ):
        raise ContratoSaudeError("O diretório de saúde mudou durante a inspeção.")
    resultado = _classificar_documentos(documentos, publicacao)
    if temporario:
        return InspecaoDocumentalSaude(SituacaoDocumentalSaude.TENTATIVA_INCOMPLETA), documentos
    return resultado, documentos


_ERROS_DOCUMENTAIS = (OSError, LayoutPublicavelError, ContratoSaudeError)


def inspecionar_artefatos_saude(
    operacao: Path, publicacao_esperada: VinculoPublicacaoSaude,
) -> InspecaoDocumentalSaude:
    """Inspeção independente, sem escrita, retomada ou decisão administrativa."""
    try:
        _validar_publicacao_esperada(publicacao_esperada)
        saude = _diretorio_saude(operacao, publicacao_esperada)
        inspecao, _ = _ler_conjunto(saude, publicacao_esperada)
        return inspecao
    except _ERROS_DOCUMENTAIS:
        return InspecaoDocumentalSaude(SituacaoDocumentalSaude.INCOMPATIVEL)


def _mover_sem_substituir_windows(temporario: Path, destino: Path) -> None:
    if sys.platform != "win32" or temporario.parent != destino.parent:
        raise OSError("A publicação exclusiva exige o mesmo diretório Windows.")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    mover = kernel.MoveFileExW
    mover.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
    mover.restype = wintypes.BOOL
    # WRITE_THROUGH, sem REPLACE_EXISTING, COPY_ALLOWED ou hard link.
    if not mover(os.fspath(temporario), os.fspath(destino), 0x8):
        raise ctypes.WinError(ctypes.get_last_error())


def _publicar(
    saude: Path, publicacao: VinculoPublicacaoSaude, nome: str, conteudo: bytes,
    documentos: dict[str, DocumentoSaude], verificar_acl,
) -> ResultadoPersistenciaSaude:
    etapa = EtapaPersistenciaSaude.ESCRITA
    temporario = saude / f".{nome}.{uuid4().hex}.tmp"
    destino = saude / nome
    limite = _CONTRATOS[nome][1]
    try:
        diretorio = _diretorio_real(saude)
        if verificar_acl is not None:
            verificar_acl(saude)
        gravar_novo(temporario, conteudo)
        if _ler_bytes_arquivo(temporario, limite) != conteudo:
            raise ContratoSaudeError("Os bytes escritos divergem do documento canônico.")
        if verificar_acl is not None:
            verificar_acl(temporario)
        etapa = EtapaPersistenciaSaude.PUBLICACAO
        if not os.path.samestat(diretorio, _diretorio_real(saude)):
            raise ContratoSaudeError("O diretório de publicação mudou.")
        _mover_sem_substituir_windows(temporario, destino)
        etapa = EtapaPersistenciaSaude.SINCRONIZACAO
        sincronizar_volume_windows(saude)
        etapa = EtapaPersistenciaSaude.RELEITURA
        if (
            not os.path.samestat(diretorio, _diretorio_real(saude))
            or _ler_bytes_arquivo(destino, limite) != conteudo
        ):
            raise ContratoSaudeError("O documento publicado não pôde ser comprovado.")
        if verificar_acl is not None:
            verificar_acl(destino)
        inspecao, relidos = _ler_conjunto(saude, publicacao)
        if relidos != documentos or inspecao.situacao != _classificar_documentos(documentos, publicacao).situacao:
            raise ContratoSaudeError("Os documentos mudaram durante a publicação.")
    except _ERROS_DOCUMENTAIS:
        return ResultadoPersistenciaSaude(False, etapa)
    return ResultadoPersistenciaSaude(True, etapa, hashlib.sha256(conteudo).hexdigest())


def reservar_tentativa_saude(operacao: Path, tentativa: TentativaSaude, *, verificar_acl=None) -> ResultadoPersistenciaSaude:
    """Reserva única. Qualquer entrada preexistente em health impede nova reserva."""
    try:
        if type(tentativa) is not TentativaSaude:
            raise ContratoSaudeError("A reserva exige um documento de tentativa.")
        conteudo = serializar_documento_saude(tentativa)
        saude = _diretorio_saude(operacao, tentativa.publication)
    except _ERROS_DOCUMENTAIS:
        return ResultadoPersistenciaSaude(False, EtapaPersistenciaSaude.VALIDACAO)
    try:
        if any(item.name.casefold() == NOME_DIRETORIO_SAUDE for item in saude.parent.iterdir()):
            raise FileExistsError("Já existe uma entrada de saúde nesta operação.")
        saude.mkdir(exist_ok=False)
    except OSError:
        return ResultadoPersistenciaSaude(False, EtapaPersistenciaSaude.RESERVA)
    return _publicar(
        saude, tentativa.publication, NOME_TENTATIVA, conteudo, {NOME_TENTATIVA: tentativa}, verificar_acl,
    )


def publicar_artefato_saude(
    operacao: Path, publicacao_esperada: VinculoPublicacaoSaude, documento: ExecucaoSaude | EvidenciaSaude | FalhaSaude,
    *, verificar_acl=None,
) -> ResultadoPersistenciaSaude:
    """Persiste documento da tentativa atual. A exclusividade administrativa cabe ao chamador."""
    try:
        conteudo = serializar_documento_saude(documento)
        nome = _NOMES_POR_MODELO[type(documento)]
        _validar_publicacao_esperada(publicacao_esperada)
        saude = _diretorio_saude(operacao, publicacao_esperada)
        inspecao, documentos = _ler_conjunto(saude, publicacao_esperada)
        if (
            nome == NOME_TENTATIVA or nome in documentos
            or inspecao.situacao not in {SituacaoDocumentalSaude.TENTATIVA_SEM_EXECUCAO,
                                        SituacaoDocumentalSaude.EXECUCAO_SEM_EVIDENCIA}
        ):
            raise ContratoSaudeError("A cadeia atual não aceita este documento de saúde.")
        documentos[nome] = documento
        _classificar_documentos(documentos, publicacao_esperada)
    except _ERROS_DOCUMENTAIS:
        return ResultadoPersistenciaSaude(False, EtapaPersistenciaSaude.VALIDACAO)
    return _publicar(saude, publicacao_esperada, nome, conteudo, documentos, verificar_acl)
