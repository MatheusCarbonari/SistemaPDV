"""Fundação fail-closed do coordenador administrativo T60-C.1."""

from __future__ import annotations

import csv
import ctypes
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import time
from typing import Callable, Protocol
from uuid import UUID, uuid4

from database.migracoes import (
    MigracaoError,
    executar_migracoes,
    inspecionar_migracao,
    validar_estrutura_versao,
)
from database.schema import VERSAO_ESQUEMA
from services.contexto_instalacao_service import (
    CONTRATO_MANUTENCAO_VERSAO,
    ContextoInstalacao,
    ContextoInstalacaoError,
    obter_contrato_acl,
    validar_contexto_comercial_para_manutencao,
    validar_identidade_comercial_para_manutencao,
)
from services.instancia_unica_service import (
    BackendMutex,
    InstanciaUnicaError,
    adquirir_manutencao_exclusiva,
)
from services.backup_local_service import (
    BackupLocalError,
    criar_copia_sqlite_consistente,
)
import services.manifesto_pacote_service as manifesto_service
from services.manifesto_pacote_service import (
    ManifestoPacoteError,
    ResultadoVerificacaoPacote,
    copiar_pacote_externo_para_staging,
    serializar_json_canonico,
    verificar_pacote_assinado,
)
from services.version_service import obter_identificacao_aplicativo


CONTRATO_COORDENADOR_VERSAO = 1
STATUS_MANUTENCAO_PREPARANDO = "UPDATE_PREPARING"
STATUS_MANUTENCAO_RESTRITA = "UPDATE_RESTRICTED"
LIMITE_DIARIO = 256 * 1024
SID_SYSTEM = "S-1-5-18"
SID_ADMINISTRADORES = "S-1-5-32-544"
DIREITO_CONTROLE_TOTAL = 0x1F01FF
DIREITO_LER_EXECUTAR = 0x200A9
MASCARA_ESCRITA_CONTROLE = 0x500D0156
CAUSA_OPERACAO_EXISTENTE = "EXISTING_OPERATION_REQUIRES_REVIEW"
CAUSA_OPERACOES_AMBIGUAS = "UPDATE_HISTORY_AMBIGUOUS"
CONTRATO_EVIDENCIA_BACKUP_VERSAO = 1
NOME_DIRETORIO_BACKUP_ATUALIZACAO = "backup"
NOME_BACKUP_ATUALIZACAO = "pre-update.sqlite3"
NOME_EVIDENCIA_BACKUP = "backup-evidence.json"
CONTRATO_EVIDENCIA_MIGRACAO_VERSAO = 1
NOME_DIRETORIO_MIGRACAO = "migration"
NOME_TENTATIVA_MIGRACAO = "migration-attempt.json"
NOME_EVIDENCIA_MIGRACAO = "migration-evidence.json"
NOME_FALHA_MIGRACAO = "migration-failure.json"
POLITICAS_SEM_MIGRACAO_RECONHECIDAS = frozenset(
    {"T60-SEM-MIGRACAO-V1"}
)

_CAMPOS_EVENTO = frozenset(
    {
        "contract_version",
        "operation_id",
        "sequence",
        "timestamp_utc",
        "product_id",
        "environment",
        "environment_id",
        "installation_id",
        "previous_state",
        "state",
        "validation",
        "previous_event_sha256",
        "application_version_source",
        "schema_version_source",
        "package_id",
        "build_id",
        "error_code",
    }
)
_CAMPOS_ESTADO = frozenset(
    {
        "contract_version",
        "operation_id",
        "product_id",
        "environment",
        "environment_id",
        "installation_id",
        "state",
        "sequence",
        "last_event_sha256",
        "application_version_source",
        "schema_version_source",
        "package_id",
        "build_id",
        "updated_at_utc",
    }
)
_CAMPOS_EVIDENCIA_BACKUP = frozenset(
    {
        "contract_version",
        "operation_id",
        "product_id",
        "environment_id",
        "installation_id",
        "package_id",
        "build_id",
        "application_version_source",
        "schema_version_source",
        "backup_file",
        "size_bytes",
        "sha256",
        "validated_at_utc",
    }
)
_CAMPOS_EVIDENCIA_MIGRACAO = frozenset(
    {
        "contract_version",
        "operation_id",
        "product_id",
        "environment_id",
        "installation_id",
        "package_id",
        "build_id",
        "application_version_source",
        "schema_version_source",
        "schema_version_target",
        "migration_ids_applied",
        "backup_evidence_file",
        "backup_sha256",
        "backup_size_bytes",
        "integrity_check",
        "foreign_key_check",
        "strict_schema_validated",
        "installation_identity_preserved",
        "validated_at_utc",
    }
)
_CAMPOS_TENTATIVA_MIGRACAO = frozenset(
    {
        "contract_version",
        "operation_id",
        "product_id",
        "environment_id",
        "installation_id",
        "package_id",
        "build_id",
        "schema_version_source",
        "schema_version_target",
        "migration_ids_planned",
        "update_policy_id",
        "homologation_reference",
        "backup_sha256",
        "backup_size_bytes",
        "recorded_at_utc",
    }
)


class EstadoAtualizacao(str, Enum):
    PREPARING = "PREPARING"
    PACKAGE_STAGED = "PACKAGE_STAGED"
    PACKAGE_VALIDATING = "PACKAGE_VALIDATING"
    PACKAGE_VALIDATED = "PACKAGE_VALIDATED"
    BACKUP_VALIDATED = "BACKUP_VALIDATED"
    MIGRATION_COMPLETED = "MIGRATION_COMPLETED"
    APPLICATION_PUBLISHED = "APPLICATION_PUBLISHED"
    HEALTH_VALIDATED = "HEALTH_VALIDATED"
    COMPLETED = "COMPLETED"
    RESTRICTED_MAINTENANCE = "RESTRICTED_MAINTENANCE"


TRANSICOES_ATUALIZACAO = {
    EstadoAtualizacao.PREPARING: frozenset(
        {EstadoAtualizacao.PACKAGE_STAGED, EstadoAtualizacao.RESTRICTED_MAINTENANCE}
    ),
    EstadoAtualizacao.PACKAGE_STAGED: frozenset(
        {
            EstadoAtualizacao.PACKAGE_VALIDATING,
            EstadoAtualizacao.RESTRICTED_MAINTENANCE,
        }
    ),
    EstadoAtualizacao.PACKAGE_VALIDATING: frozenset(
        {
            EstadoAtualizacao.PACKAGE_VALIDATED,
            EstadoAtualizacao.RESTRICTED_MAINTENANCE,
        }
    ),
    EstadoAtualizacao.PACKAGE_VALIDATED: frozenset(
        {EstadoAtualizacao.BACKUP_VALIDATED, EstadoAtualizacao.RESTRICTED_MAINTENANCE}
    ),
    EstadoAtualizacao.BACKUP_VALIDATED: frozenset(
        {
            EstadoAtualizacao.MIGRATION_COMPLETED,
            EstadoAtualizacao.RESTRICTED_MAINTENANCE,
        }
    ),
    EstadoAtualizacao.MIGRATION_COMPLETED: frozenset(
        {
            EstadoAtualizacao.APPLICATION_PUBLISHED,
            EstadoAtualizacao.RESTRICTED_MAINTENANCE,
        }
    ),
    EstadoAtualizacao.APPLICATION_PUBLISHED: frozenset(
        {
            EstadoAtualizacao.HEALTH_VALIDATED,
            EstadoAtualizacao.RESTRICTED_MAINTENANCE,
        }
    ),
    EstadoAtualizacao.HEALTH_VALIDATED: frozenset(
        {EstadoAtualizacao.COMPLETED, EstadoAtualizacao.RESTRICTED_MAINTENANCE}
    ),
    EstadoAtualizacao.COMPLETED: frozenset(),
    EstadoAtualizacao.RESTRICTED_MAINTENANCE: frozenset(),
}


class CoordenadorAtualizacaoError(RuntimeError):
    pass


class AutorizacaoCoordenadorError(CoordenadorAtualizacaoError):
    pass


class AncoraConfiancaAusenteError(CoordenadorAtualizacaoError):
    pass


class ExclusividadeAtualizacaoError(CoordenadorAtualizacaoError):
    pass


class StagingAtualizacaoError(CoordenadorAtualizacaoError):
    pass


class DiarioAtualizacaoError(CoordenadorAtualizacaoError):
    pass


class PacoteAtualizacaoRecusadoError(CoordenadorAtualizacaoError):
    pass


class BackupPreAtualizacaoError(CoordenadorAtualizacaoError):
    pass


class MigracaoCoordenadaError(CoordenadorAtualizacaoError):
    pass


@dataclass(frozen=True, slots=True)
class ResultadoPreparacaoAtualizacao:
    operacao_id: str
    estado: EstadoAtualizacao
    staging: Path
    diario: Path
    pacote: ResultadoVerificacaoPacote


@dataclass(frozen=True, slots=True)
class EvidenciaBackupPreAtualizacao:
    operacao_id: str
    instalacao_id: str
    caminho_backup: Path
    tamanho_bytes: int
    sha256: str
    versao_schema: int


@dataclass(frozen=True, slots=True)
class ResultadoBackupPreAtualizacao:
    operacao_id: str
    estado: EstadoAtualizacao
    backup: Path
    evidencia: Path
    sha256: str
    tamanho_bytes: int


@dataclass(frozen=True, slots=True)
class EvidenciaMigracaoCoordenada:
    operacao_id: str
    instalacao_id: str
    versao_origem: int
    versao_destino: int
    migracoes_aplicadas: tuple[str, ...]
    backup_sha256: str
    validada_em_utc: str


@dataclass(frozen=True, slots=True)
class ResultadoMigracaoCoordenada:
    operacao_id: str
    estado: EstadoAtualizacao
    evidencia: Path
    versao_origem: int
    versao_destino: int
    migracoes_aplicadas: tuple[str, ...]


@dataclass(slots=True)
class _DiarioAtualizacao:
    contexto: ContextoInstalacao
    operacao_id: str
    diretorio: Path
    estado: EstadoAtualizacao
    sequencia: int
    ultimo_hash: str | None
    versao_aplicativo_origem: str
    versao_schema_origem: int
    agora: Callable[[], datetime]
    pacote_id: str | None = None
    build_id: str | None = None


class ProvedorBackupPreAtualizacao(Protocol):
    def criar_e_validar(self, contexto: ContextoInstalacao, operacao_id: str) -> object: ...


class ExecutorMigracaoCoordenada(Protocol):
    def executar_e_validar(self, contexto: ContextoInstalacao, evidencia_backup: object) -> object: ...


class PublicadorAplicacaoCoordenada(Protocol):
    def publicar(self, contexto: ContextoInstalacao, staging: Path) -> object: ...


class VerificadorSaudeAtualizacao(Protocol):
    def verificar(self, contexto: ContextoInstalacao, evidencia_publicacao: object) -> object: ...


class RecuperadorAdministrativoAtualizacao(Protocol):
    def inspecionar(self, contexto: ContextoInstalacao, operacao_id: str) -> object: ...


def preparar_atualizacao_comercial(
    origem_pacote: str | Path,
    contexto: ContextoInstalacao,
    *,
    verificar_administrador: Callable[[], bool] | None = None,
    verificar_aplicativo_encerrado: Callable[[], bool] | None = None,
    backend_mutex: BackendMutex | None = None,
    agora: Callable[[], datetime] | None = None,
    gerar_operacao_id: Callable[[], str] | None = None,
    ao_transicionar: Callable[[EstadoAtualizacao], None] | None = None,
    verificar_acl_administrativa: Callable[[Path, str], dict] | None = None,
) -> ResultadoPreparacaoAtualizacao:
    """Prepara e autentica no staging; não altera banco nem executáveis."""
    _exigir_administrador(verificar_administrador or _processo_windows_elevado)
    operacao_id = (gerar_operacao_id or (lambda: str(uuid4())))()
    _validar_uuid(operacao_id)
    relogio = agora or (lambda: datetime.now(UTC))
    manutencao_publicada = False
    diario = None

    try:
        with adquirir_manutencao_exclusiva(
            contexto,
            backend=backend_mutex,
        ) as exclusividade:
            if exclusividade.mutex_abandonado:
                raise ExclusividadeAtualizacaoError(
                    "A exclusividade anterior terminou de forma inesperada."
                )
            validar_identidade_comercial_para_manutencao(contexto)
            if not manifesto_service.CHAVES_PUBLICAS_COMERCIAIS:
                raise AncoraConfiancaAusenteError(
                    "Nenhuma âncora comercial foi autorizada para atualizações."
                )
            _exigir_aplicativo_encerrado(
                verificar_aplicativo_encerrado
                or _nenhum_sistema_pdv_em_execucao
            )
            origem = _validar_origem_externa(origem_pacote, contexto)
            verificador_acl = (
                verificar_acl_administrativa or _verificar_acl_administrativa_windows
            )
            raiz_coordenador, operacoes = _preparar_area_administrativa(
                contexto,
                verificador_acl,
            )
            try:
                operacoes_existentes = tuple(operacoes.iterdir())
            except OSError as erro:
                raise StagingAtualizacaoError(
                    "O histórico administrativo não pôde ser inspecionado."
                ) from erro
            if operacoes_existentes:
                _bloquear_por_operacoes_existentes(
                    contexto,
                    operacoes,
                    operacoes_existentes,
                    verificador_acl,
                )
            validar_contexto_comercial_para_manutencao(contexto)
            versao_aplicativo, versao_schema = _obter_origem_confiavel(contexto)
            _publicar_estado_manutencao(
                contexto,
                STATUS_MANUTENCAO_PREPARANDO,
                operacao_id,
                EstadoAtualizacao.PREPARING,
            )
            manutencao_publicada = True

            diretorio_operacao = operacoes / operacao_id
            diretorio_operacao.mkdir(exist_ok=False)
            eventos = diretorio_operacao / "events"
            staging = diretorio_operacao / "staging"
            eventos.mkdir()
            staging.mkdir()
            _validar_area_sob_raiz(raiz_coordenador, diretorio_operacao)
            for caminho in (diretorio_operacao, eventos, staging):
                _comprovar_acl_administrativa(
                    caminho,
                    obter_contrato_acl(contexto).grupo_operadores,
                    False,
                    verificador_acl,
                )
            diario = _iniciar_diario(
                contexto,
                operacao_id,
                diretorio_operacao,
                versao_aplicativo,
                versao_schema,
                relogio,
            )
            _notificar_transicao(ao_transicionar, EstadoAtualizacao.PREPARING)

            copiar_pacote_externo_para_staging(origem, staging)
            _transicionar(
                diario,
                EstadoAtualizacao.PACKAGE_STAGED,
                "PACKAGE_COPIED_TO_PROTECTED_STAGING",
            )
            _publicar_estado_manutencao(
                contexto,
                EstadoAtualizacao.PACKAGE_STAGED.value,
                operacao_id,
                EstadoAtualizacao.PACKAGE_STAGED,
            )
            _notificar_transicao(ao_transicionar, EstadoAtualizacao.PACKAGE_STAGED)
            _transicionar(
                diario,
                EstadoAtualizacao.PACKAGE_VALIDATING,
                "STAGED_COPY_SELECTED_FOR_VERIFICATION",
            )
            _publicar_estado_manutencao(
                contexto,
                EstadoAtualizacao.PACKAGE_VALIDATING.value,
                operacao_id,
                EstadoAtualizacao.PACKAGE_VALIDATING,
            )
            _notificar_transicao(
                ao_transicionar,
                EstadoAtualizacao.PACKAGE_VALIDATING,
            )

            pacote = verificar_pacote_assinado(
                staging,
                contexto=contexto,
                versao_aplicativo_origem=versao_aplicativo,
                versao_schema_origem=versao_schema,
            )
            _transicionar(
                diario,
                EstadoAtualizacao.PACKAGE_VALIDATED,
                "SIGNED_PACKAGE_FULLY_VERIFIED",
                pacote=pacote,
            )
            _publicar_estado_manutencao(
                contexto,
                EstadoAtualizacao.PACKAGE_VALIDATED.value,
                operacao_id,
                EstadoAtualizacao.PACKAGE_VALIDATED,
            )
            _notificar_transicao(
                ao_transicionar,
                EstadoAtualizacao.PACKAGE_VALIDATED,
            )
            inspecionar_diario_atualizacao(contexto, operacao_id)
            return ResultadoPreparacaoAtualizacao(
                operacao_id,
                EstadoAtualizacao.PACKAGE_VALIDATED,
                staging,
                diretorio_operacao / "state.json",
                pacote,
            )
    except BaseException as erro:
        if manutencao_publicada:
            if diario is not None and (
                diario.estado is not EstadoAtualizacao.RESTRICTED_MAINTENANCE
            ):
                try:
                    _transicionar(
                        diario,
                        EstadoAtualizacao.RESTRICTED_MAINTENANCE,
                        "PREPARATION_FAILED",
                        codigo_erro=type(erro).__name__,
                    )
                except Exception:
                    pass
            try:
                _publicar_estado_manutencao(
                    contexto,
                    STATUS_MANUTENCAO_RESTRITA,
                    operacao_id,
                    EstadoAtualizacao.RESTRICTED_MAINTENANCE,
                )
            except Exception:
                pass
        if isinstance(erro, CoordenadorAtualizacaoError):
            raise
        if isinstance(erro, ManifestoPacoteError):
            raise PacoteAtualizacaoRecusadoError(
                "O pacote preparado não atende ao contrato comercial."
            ) from erro
        if isinstance(erro, (InstanciaUnicaError, ContextoInstalacaoError)):
            raise ExclusividadeAtualizacaoError(
                "A instalação não está disponível para atualização administrativa."
            ) from erro
        if isinstance(erro, MigracaoError):
            raise PacoteAtualizacaoRecusadoError(
                "A versão confiável do banco não pôde ser comprovada."
            ) from erro
        if isinstance(erro, Exception):
            raise CoordenadorAtualizacaoError(
                "A preparação falhou e a instalação permanece restrita."
            ) from erro
        raise


def avancar_backup_pre_atualizacao(
    operacao_id: str,
    contexto: ContextoInstalacao,
    *,
    verificar_administrador: Callable[[], bool] | None = None,
    verificar_aplicativo_encerrado: Callable[[], bool] | None = None,
    backend_mutex: BackendMutex | None = None,
    agora: Callable[[], datetime] | None = None,
    verificar_acl_administrativa: Callable[[Path, str], dict] | None = None,
    ao_avancar: Callable[[str], None] | None = None,
    criar_copia: Callable[..., Path] = criar_copia_sqlite_consistente,
) -> ResultadoBackupPreAtualizacao:
    """Valida e registra o backup da operação já preparada, sem migrar."""
    _exigir_administrador(verificar_administrador or _processo_windows_elevado)
    _validar_uuid(operacao_id)
    relogio = agora or (lambda: datetime.now(UTC))
    diario: _DiarioAtualizacao | None = None

    try:
        with adquirir_manutencao_exclusiva(
            contexto,
            backend=backend_mutex,
        ) as exclusividade:
            if exclusividade.mutex_abandonado:
                raise ExclusividadeAtualizacaoError(
                    "A exclusividade anterior terminou de forma inesperada."
                )
            validar_identidade_comercial_para_manutencao(contexto)
            if not manifesto_service.CHAVES_PUBLICAS_COMERCIAIS:
                raise AncoraConfiancaAusenteError(
                    "Nenhuma âncora comercial foi autorizada para atualizações."
                )
            _exigir_aplicativo_encerrado(
                verificar_aplicativo_encerrado
                or _nenhum_sistema_pdv_em_execucao
            )
            verificador_acl = (
                verificar_acl_administrativa
                or _verificar_acl_administrativa_windows
            )
            _, operacoes = _preparar_area_administrativa(
                contexto,
                verificador_acl,
            )
            diretorio_operacao = _selecionar_operacao_exclusiva(
                contexto,
                operacoes,
                operacao_id,
                verificador_acl,
            )
            contrato = obter_contrato_acl(contexto)
            eventos = diretorio_operacao / "events"
            staging = diretorio_operacao / "staging"
            for caminho in (diretorio_operacao, eventos, staging):
                _validar_area_sob_raiz(operacoes, caminho)
                _comprovar_acl_administrativa(
                    caminho,
                    contrato.grupo_operadores,
                    False,
                    verificador_acl,
                )

            estado = inspecionar_diario_atualizacao(contexto, operacao_id)
            if estado["state"] != EstadoAtualizacao.PACKAGE_VALIDATED.value:
                raise BackupPreAtualizacaoError(
                    "A operação não está pronta para o backup pré-atualização."
                )
            diario = _carregar_diario_existente(
                contexto,
                diretorio_operacao,
                estado,
                relogio,
            )
            _validar_origem_sqlite_administrativa(contexto)
            versao_aplicativo, versao_schema = _obter_origem_confiavel(contexto)
            if (
                versao_aplicativo != diario.versao_aplicativo_origem
                or versao_schema != diario.versao_schema_origem
            ):
                raise BackupPreAtualizacaoError(
                    "A origem mudou desde a preparação administrativa."
                )
            pacote = verificar_pacote_assinado(
                staging,
                contexto=contexto,
                versao_aplicativo_origem=versao_aplicativo,
                versao_schema_origem=versao_schema,
            )
            if (
                pacote.pacote_id != diario.pacote_id
                or pacote.build_id != diario.build_id
            ):
                raise PacoteAtualizacaoRecusadoError(
                    "O pacote no staging não corresponde ao diário administrativo."
                )

            diretorio_backup = diretorio_operacao / NOME_DIRETORIO_BACKUP_ATUALIZACAO
            if diretorio_backup.exists() or diretorio_backup.is_symlink():
                raise BackupPreAtualizacaoError(
                    "Já existe resultado ou tentativa de backup nesta operação."
                )
            diretorio_backup.mkdir(exist_ok=False)
            _validar_area_sob_raiz(diretorio_operacao, diretorio_backup)
            _comprovar_acl_administrativa(
                diretorio_backup,
                contrato.grupo_operadores,
                False,
                verificador_acl,
            )
            _validar_origem_sqlite_administrativa(contexto)
            _notificar_etapa_backup(ao_avancar, "BEFORE_BACKUP")
            caminho_backup = diretorio_backup / NOME_BACKUP_ATUALIZACAO
            copia_publicada = criar_copia(
                contexto.caminhos.banco,
                caminho_backup,
                validador=lambda caminho: _validar_backup_sqlite_atualizacao(
                    caminho,
                    versao_schema,
                ),
            )
            try:
                if not os.path.samefile(copia_publicada, caminho_backup):
                    raise OSError
            except (OSError, TypeError) as erro:
                raise BackupPreAtualizacaoError(
                    "O provedor não publicou a cópia no destino administrativo."
                ) from erro
            _notificar_etapa_backup(ao_avancar, "BACKUP_PUBLISHED")
            evidencia = _publicar_evidencia_backup(
                diario,
                caminho_backup,
                versao_schema,
            )
            _notificar_etapa_backup(ao_avancar, "EVIDENCE_PUBLISHED")
            evidencia_validada = inspecionar_evidencia_backup_pre_atualizacao(
                contexto,
                operacao_id,
            )
            _transicionar(
                diario,
                EstadoAtualizacao.BACKUP_VALIDATED,
                f"SQLITE_BACKUP_VALIDATED_SHA256_{evidencia_validada.sha256}",
            )
            _publicar_estado_manutencao(
                contexto,
                EstadoAtualizacao.BACKUP_VALIDATED.value,
                operacao_id,
                EstadoAtualizacao.BACKUP_VALIDATED,
            )
            _notificar_etapa_backup(ao_avancar, "BACKUP_VALIDATED")
            inspecionar_diario_atualizacao(contexto, operacao_id)
            return ResultadoBackupPreAtualizacao(
                operacao_id=operacao_id,
                estado=EstadoAtualizacao.BACKUP_VALIDATED,
                backup=caminho_backup,
                evidencia=evidencia,
                sha256=evidencia_validada.sha256,
                tamanho_bytes=evidencia_validada.tamanho_bytes,
            )
    except BaseException as erro:
        if diario is not None and (
            diario.estado is not EstadoAtualizacao.RESTRICTED_MAINTENANCE
        ):
            try:
                _transicionar(
                    diario,
                    EstadoAtualizacao.RESTRICTED_MAINTENANCE,
                    "BACKUP_PREPARATION_FAILED",
                    codigo_erro=type(erro).__name__,
                )
            except Exception:
                pass
            try:
                _publicar_estado_manutencao(
                    contexto,
                    STATUS_MANUTENCAO_RESTRITA,
                    operacao_id,
                    EstadoAtualizacao.RESTRICTED_MAINTENANCE,
                )
            except Exception:
                pass
        if isinstance(erro, CoordenadorAtualizacaoError):
            raise
        if isinstance(erro, ManifestoPacoteError):
            raise PacoteAtualizacaoRecusadoError(
                "O pacote em staging deixou de atender ao contrato comercial."
            ) from erro
        if isinstance(erro, BackupLocalError):
            raise BackupPreAtualizacaoError(
                "O backup pré-atualização não pôde ser produzido com segurança."
            ) from erro
        if isinstance(erro, MigracaoError):
            raise BackupPreAtualizacaoError(
                "A estrutura SQLite não pôde ser comprovada."
            ) from erro
        if isinstance(erro, (InstanciaUnicaError, ContextoInstalacaoError)):
            raise ExclusividadeAtualizacaoError(
                "A instalação não está disponível para o backup administrativo."
            ) from erro
        if isinstance(erro, Exception):
            raise BackupPreAtualizacaoError(
                "O backup falhou e a instalação permanece restrita."
            ) from erro
        raise


def avancar_migracao_coordenada(
    operacao_id: str,
    contexto: ContextoInstalacao,
    *,
    verificar_administrador: Callable[[], bool] | None = None,
    verificar_aplicativo_encerrado: Callable[[], bool] | None = None,
    backend_mutex: BackendMutex | None = None,
    agora: Callable[[], datetime] | None = None,
    verificar_acl_administrativa: Callable[[Path, str], dict] | None = None,
    ao_avancar: Callable[[str], None] | None = None,
) -> ResultadoMigracaoCoordenada:
    """Executa somente a rota T58 autorizada para um UUID com backup validado."""
    _exigir_administrador(verificar_administrador or _processo_windows_elevado)
    _validar_uuid(operacao_id)
    relogio = agora or (lambda: datetime.now(UTC))
    diario: _DiarioAtualizacao | None = None
    diretorio_migracao: Path | None = None
    etapa = "PRE_VALIDATION"
    banco_pode_ter_mudado = False
    versao_origem: int | None = None
    versao_destino: int | None = None
    migracoes_planejadas: tuple[str, ...] = ()

    try:
        with adquirir_manutencao_exclusiva(
            contexto,
            backend=backend_mutex,
        ) as exclusividade:
            if exclusividade.mutex_abandonado:
                raise ExclusividadeAtualizacaoError(
                    "A exclusividade anterior terminou de forma inesperada."
                )
            validar_identidade_comercial_para_manutencao(contexto)
            if not manifesto_service.CHAVES_PUBLICAS_COMERCIAIS:
                raise AncoraConfiancaAusenteError(
                    "Nenhuma âncora comercial foi autorizada para atualizações."
                )
            _exigir_aplicativo_encerrado(
                verificar_aplicativo_encerrado
                or _nenhum_sistema_pdv_em_execucao
            )
            verificador_acl = (
                verificar_acl_administrativa
                or _verificar_acl_administrativa_windows
            )
            _, operacoes = _preparar_area_administrativa(
                contexto,
                verificador_acl,
            )
            diretorio_operacao = _selecionar_operacao_exclusiva(
                contexto,
                operacoes,
                operacao_id,
                verificador_acl,
            )
            contrato = obter_contrato_acl(contexto)
            eventos = diretorio_operacao / "events"
            staging = diretorio_operacao / "staging"
            diretorio_backup = (
                diretorio_operacao / NOME_DIRETORIO_BACKUP_ATUALIZACAO
            )
            for caminho in (
                diretorio_operacao,
                eventos,
                staging,
            ):
                _validar_area_sob_raiz(operacoes, caminho)
                _comprovar_acl_administrativa(
                    caminho,
                    contrato.grupo_operadores,
                    False,
                    verificador_acl,
                )

            estado = inspecionar_diario_atualizacao(contexto, operacao_id)
            if estado["state"] != EstadoAtualizacao.BACKUP_VALIDATED.value:
                raise MigracaoCoordenadaError(
                    "A operação não está pronta para a migração coordenada."
                )
            diario = _carregar_diario_existente(
                contexto,
                diretorio_operacao,
                estado,
                relogio,
            )
            for caminho in (
                diretorio_backup,
                diretorio_backup / NOME_BACKUP_ATUALIZACAO,
                diretorio_backup / NOME_EVIDENCIA_BACKUP,
            ):
                _validar_area_sob_raiz(operacoes, caminho)
                _comprovar_acl_administrativa(
                    caminho,
                    contrato.grupo_operadores,
                    False,
                    verificador_acl,
                )
            _validar_origem_sqlite_administrativa(contexto)
            versao_aplicativo, versao_observada = _obter_origem_confiavel(contexto)
            versao_origem = versao_observada
            if (
                versao_aplicativo != diario.versao_aplicativo_origem
                or versao_origem != diario.versao_schema_origem
            ):
                raise MigracaoCoordenadaError(
                    "A origem mudou desde a validação do backup administrativo."
                )

            pacote = verificar_pacote_assinado(
                staging,
                contexto=contexto,
                versao_aplicativo_origem=versao_aplicativo,
                versao_schema_origem=versao_origem,
            )
            if (
                pacote.pacote_id != diario.pacote_id
                or pacote.build_id != diario.build_id
            ):
                raise PacoteAtualizacaoRecusadoError(
                    "O pacote no staging não corresponde ao diário administrativo."
                )
            versao_destino = pacote.versao_schema_destino
            if versao_destino != VERSAO_ESQUEMA:
                raise MigracaoCoordenadaError(
                    "O schema de destino não corresponde ao mecanismo T58 instalado."
                )

            evidencia_backup = inspecionar_evidencia_backup_pre_atualizacao(
                contexto,
                operacao_id,
            )
            if evidencia_backup.versao_schema != versao_origem:
                raise MigracaoCoordenadaError(
                    "O backup não representa a versão de origem autorizada."
                )

            plano = inspecionar_migracao(contexto.caminhos.banco)
            migracoes_planejadas = tuple(
                item.identificador for item in plano.migracoes
            )
            _validar_plano_migracao_assinado(
                plano,
                pacote,
                versao_origem,
                versao_destino,
            )
            identidade_antes = _resumir_identidade_instalacao(contexto)

            diretorio_migracao = diretorio_operacao / NOME_DIRETORIO_MIGRACAO
            if diretorio_migracao.exists() or diretorio_migracao.is_symlink():
                raise MigracaoCoordenadaError(
                    "Já existe resultado ou tentativa de migração nesta operação."
                )
            diretorio_migracao.mkdir(exist_ok=False)
            _validar_area_sob_raiz(diretorio_operacao, diretorio_migracao)
            _comprovar_acl_administrativa(
                diretorio_migracao,
                contrato.grupo_operadores,
                False,
                verificador_acl,
            )
            _publicar_tentativa_migracao(
                diario,
                diretorio_migracao,
                versao_origem,
                versao_destino,
                migracoes_planejadas,
                evidencia_backup,
                pacote,
            )
            etapa = "ATTEMPT_RECORDED"
            _notificar_etapa_migracao(ao_avancar, etapa)

            migracoes_aplicadas: tuple[str, ...] = ()
            if migracoes_planejadas:
                _validar_origem_sqlite_administrativa(contexto)

                def validar_plano_transacional(plano_transacional) -> None:
                    _validar_plano_migracao_assinado(
                        plano_transacional,
                        pacote,
                        versao_origem,
                        versao_destino,
                    )
                    if tuple(
                        item.identificador
                        for item in plano_transacional.migracoes
                    ) != migracoes_planejadas:
                        raise MigracaoCoordenadaError(
                            "O plano T58 mudou antes da primeira alteração."
                        )

                etapa = "BEFORE_MIGRATION"
                _notificar_etapa_migracao(ao_avancar, etapa)
                banco_pode_ter_mudado = True
                resultado = executar_migracoes(
                    contexto.caminhos.banco,
                    antes_de_migrar=validar_plano_transacional,
                    validar_estrutura_estrita=True,
                )
                migracoes_aplicadas = resultado.migracoes_realizadas
                if (
                    resultado.versao_inicial != versao_origem
                    or resultado.versao_final != versao_destino
                    or migracoes_aplicadas != migracoes_planejadas
                    or not resultado.proxima_etapa_atualizacao_autorizada
                ):
                    raise MigracaoCoordenadaError(
                        "O resultado T58 diverge do plano autorizado."
                    )
                etapa = "MIGRATION_EXECUTED"
                _notificar_etapa_migracao(ao_avancar, etapa)
            else:
                etapa = "NO_MIGRATION_AUTHORIZED"
                _notificar_etapa_migracao(ao_avancar, etapa)

            verificacoes = _validar_banco_pos_migracao(
                contexto.caminhos.banco,
                versao_destino,
            )
            validar_identidade_comercial_para_manutencao(contexto)
            if _resumir_identidade_instalacao(contexto) != identidade_antes:
                raise MigracaoCoordenadaError(
                    "A identidade da instalação mudou durante a migração."
                )
            etapa = "POST_VALIDATION_COMPLETED"
            _notificar_etapa_migracao(ao_avancar, etapa)

            caminho_evidencia = _publicar_evidencia_migracao(
                diario,
                diretorio_migracao,
                versao_origem,
                versao_destino,
                migracoes_aplicadas,
                evidencia_backup,
                verificacoes,
            )
            etapa = "EVIDENCE_PUBLISHED"
            _notificar_etapa_migracao(ao_avancar, etapa)
            inspecionar_evidencia_migracao_coordenada(contexto, operacao_id)
            _transicionar(
                diario,
                EstadoAtualizacao.MIGRATION_COMPLETED,
                "SQLITE_MIGRATION_AND_POST_VALIDATION_COMPLETED",
            )
            _publicar_estado_manutencao(
                contexto,
                EstadoAtualizacao.MIGRATION_COMPLETED.value,
                operacao_id,
                EstadoAtualizacao.MIGRATION_COMPLETED,
            )
            etapa = "MIGRATION_COMPLETED"
            _notificar_etapa_migracao(ao_avancar, etapa)
            inspecionar_diario_atualizacao(contexto, operacao_id)
            return ResultadoMigracaoCoordenada(
                operacao_id=operacao_id,
                estado=EstadoAtualizacao.MIGRATION_COMPLETED,
                evidencia=caminho_evidencia,
                versao_origem=versao_origem,
                versao_destino=versao_destino,
                migracoes_aplicadas=migracoes_aplicadas,
            )
    except BaseException as erro:
        if diretorio_migracao is not None:
            try:
                _registrar_falha_migracao(
                    diretorio_migracao,
                    operacao_id,
                    contexto,
                    relogio,
                    etapa,
                    type(erro).__name__,
                    banco_pode_ter_mudado,
                    versao_origem,
                    versao_destino,
                    migracoes_planejadas,
                )
            except Exception:
                pass
        if diario is not None and (
            diario.estado is not EstadoAtualizacao.RESTRICTED_MAINTENANCE
        ):
            try:
                _transicionar(
                    diario,
                    EstadoAtualizacao.RESTRICTED_MAINTENANCE,
                    "COORDINATED_MIGRATION_FAILED",
                    codigo_erro=type(erro).__name__,
                )
            except Exception:
                pass
            try:
                _publicar_estado_manutencao(
                    contexto,
                    STATUS_MANUTENCAO_RESTRITA,
                    operacao_id,
                    EstadoAtualizacao.RESTRICTED_MAINTENANCE,
                )
            except Exception:
                pass
        if isinstance(erro, CoordenadorAtualizacaoError):
            raise
        if isinstance(erro, ManifestoPacoteError):
            raise PacoteAtualizacaoRecusadoError(
                "O pacote em staging deixou de atender ao contrato comercial."
            ) from erro
        if isinstance(erro, MigracaoError):
            raise MigracaoCoordenadaError(
                "A migração T58 falhou e a instalação permanece restrita."
            ) from erro
        if isinstance(erro, (InstanciaUnicaError, ContextoInstalacaoError)):
            raise ExclusividadeAtualizacaoError(
                "A instalação não está disponível para a migração administrativa."
            ) from erro
        if isinstance(erro, Exception):
            raise MigracaoCoordenadaError(
                "A migração falhou e a instalação permanece restrita."
            ) from erro
        raise


def inspecionar_diario_atualizacao(
    contexto: ContextoInstalacao,
    operacao_id: str,
    *,
    validar_estado_manutencao: bool = True,
) -> dict:
    """Valida sequência, encadeamento e identidade do diário durável."""
    _validar_uuid(operacao_id)
    raiz = _raiz_coordenador(contexto)
    diretorio = raiz / "operations" / operacao_id
    eventos_dir = diretorio / "events"
    try:
        _validar_area_sob_raiz(contexto.caminhos.administrativo, raiz)
        _validar_area_sob_raiz(raiz, diretorio)
        _validar_area_sob_raiz(diretorio, eventos_dir)
    except StagingAtualizacaoError as erro:
        raise DiarioAtualizacaoError(
            "O diário administrativo foi redirecionado."
        ) from erro
    estado = _ler_json_canonico_protegido(diretorio / "state.json")
    try:
        nomes = sorted(eventos_dir.iterdir())
    except OSError as erro:
        raise DiarioAtualizacaoError("O diário administrativo está ausente.") from erro
    if not nomes:
        raise DiarioAtualizacaoError("O diário administrativo não possui eventos.")
    _validar_estrutura_estado(estado)
    hash_anterior = None
    ultimo = None
    estado_anterior: EstadoAtualizacao | None = None
    identidade_operacao: tuple[object, ...] | None = None
    identidade_pacote: tuple[str, str] | None = None
    for indice, caminho in enumerate(nomes, start=1):
        if caminho.name != f"{indice:06d}.json":
            raise DiarioAtualizacaoError("A sequência do diário é divergente.")
        evento = _ler_json_canonico_protegido(caminho)
        if (
            frozenset(evento) != _CAMPOS_EVENTO
            or evento.get("contract_version") != CONTRATO_COORDENADOR_VERSAO
            or evento.get("operation_id") != operacao_id
            or evento.get("sequence") != indice
            or evento.get("previous_event_sha256") != hash_anterior
            or evento.get("product_id") != contexto.produto_id
            or evento.get("environment") != contexto.ambiente.value
            or evento.get("environment_id") != contexto.ambiente_id
            or evento.get("installation_id") != contexto.instalacao_id
        ):
            raise DiarioAtualizacaoError("Um evento administrativo é divergente.")
        estado_evento = _validar_estrutura_evento(
            evento,
            indice,
            estado_anterior,
        )
        identidade_evento = _identidade_evento(evento)
        if identidade_operacao is None:
            identidade_operacao = identidade_evento
        elif identidade_evento != identidade_operacao:
            raise DiarioAtualizacaoError(
                "A identidade técnica mudou durante a operação administrativa."
            )
        pacote_evento = (evento["package_id"], evento["build_id"])
        if pacote_evento != (None, None):
            if identidade_pacote is None:
                if estado_evento is not EstadoAtualizacao.PACKAGE_VALIDATED:
                    raise DiarioAtualizacaoError(
                        "O pacote foi identificado fora da transição de validação."
                    )
                identidade_pacote = pacote_evento
            elif pacote_evento != identidade_pacote:
                raise DiarioAtualizacaoError(
                    "Os identificadores do pacote mudaram durante a operação."
                )
        elif identidade_pacote is not None:
            raise DiarioAtualizacaoError(
                "Os identificadores do pacote desapareceram durante a operação."
            )
        if (
            estado_evento is EstadoAtualizacao.PACKAGE_VALIDATED
            and identidade_pacote is None
        ):
            raise DiarioAtualizacaoError(
                "A validação não identificou inequivocamente o pacote."
            )
        hash_anterior = hashlib.sha256(
            serializar_json_canonico(evento) + b"\n"
        ).hexdigest()
        ultimo = evento
        estado_anterior = estado_evento
    if (
        frozenset(estado) != _CAMPOS_ESTADO
        or estado.get("contract_version") != CONTRATO_COORDENADOR_VERSAO
        or estado.get("operation_id") != operacao_id
        or estado.get("sequence") != len(nomes)
        or estado.get("last_event_sha256") != hash_anterior
        or estado.get("state") != ultimo.get("state")
        or estado.get("product_id") != contexto.produto_id
        or estado.get("environment") != contexto.ambiente.value
        or estado.get("environment_id") != contexto.ambiente_id
        or estado.get("installation_id") != contexto.instalacao_id
        or _identidade_estado(estado) != identidade_operacao
        or estado.get("package_id") != ultimo.get("package_id")
        or estado.get("build_id") != ultimo.get("build_id")
    ):
        raise DiarioAtualizacaoError("O estado corrente diverge do diário.")
    try:
        EstadoAtualizacao(estado["state"])
    except (KeyError, ValueError) as erro:
        raise DiarioAtualizacaoError("O diário possui estado desconhecido.") from erro
    if not validar_estado_manutencao:
        return estado
    manutencao = _ler_json_canonico_protegido(contexto.caminhos.estado_manutencao)
    estado_atual = EstadoAtualizacao(estado["state"])
    status_esperado = (
        STATUS_MANUTENCAO_RESTRITA
        if estado_atual is EstadoAtualizacao.RESTRICTED_MAINTENANCE
        else (
            STATUS_MANUTENCAO_PREPARANDO
            if estado_atual is EstadoAtualizacao.PREPARING
            else estado_atual.value
        )
    )
    bloqueio_sem_transicao = (
        manutencao.get("status") == STATUS_MANUTENCAO_RESTRITA
        and manutencao.get("block_reason") == CAUSA_OPERACAO_EXISTENTE
    )
    if (
        manutencao.get("contract_version") != CONTRATO_MANUTENCAO_VERSAO
        or manutencao.get("product_id") != contexto.produto_id
        or manutencao.get("environment_id") != contexto.ambiente_id
        or manutencao.get("installation_id") != contexto.instalacao_id
        or manutencao.get("operation_id") != operacao_id
        or manutencao.get("coordinator_state") != estado_atual.value
        or (
            manutencao.get("status") != status_esperado
            and not bloqueio_sem_transicao
        )
    ):
        raise DiarioAtualizacaoError(
            "O estado de manutenção diverge do diário administrativo."
        )
    return estado


def inspecionar_evidencia_backup_pre_atualizacao(
    contexto: ContextoInstalacao,
    operacao_id: str,
) -> EvidenciaBackupPreAtualizacao:
    """Revalida arquivo, hash e metadados sem restaurar a cópia."""
    _validar_uuid(operacao_id)
    diretorio = (
        _raiz_coordenador(contexto)
        / "operations"
        / operacao_id
        / NOME_DIRETORIO_BACKUP_ATUALIZACAO
    )
    try:
        _validar_area_sob_raiz(contexto.caminhos.administrativo, diretorio)
    except StagingAtualizacaoError as erro:
        raise BackupPreAtualizacaoError(
            "A evidência de backup foi redirecionada."
        ) from erro
    documento = _ler_json_canonico_protegido(
        diretorio / NOME_EVIDENCIA_BACKUP
    )
    if (
        frozenset(documento) != _CAMPOS_EVIDENCIA_BACKUP
        or documento.get("contract_version")
        != CONTRATO_EVIDENCIA_BACKUP_VERSAO
        or documento.get("operation_id") != operacao_id
        or documento.get("product_id") != contexto.produto_id
        or documento.get("environment_id") != contexto.ambiente_id
        or documento.get("installation_id") != contexto.instalacao_id
        or documento.get("backup_file") != NOME_BACKUP_ATUALIZACAO
        or isinstance(documento.get("size_bytes"), bool)
        or not isinstance(documento.get("size_bytes"), int)
        or documento["size_bytes"] <= 0
        or not _sha256_valido(documento.get("sha256"))
        or isinstance(documento.get("schema_version_source"), bool)
        or not isinstance(documento.get("schema_version_source"), int)
        or not all(
            isinstance(documento.get(campo), str) and documento[campo]
            for campo in (
                "package_id",
                "build_id",
                "application_version_source",
                "validated_at_utc",
            )
        )
    ):
        raise BackupPreAtualizacaoError(
            "A evidência de backup é estruturalmente inválida."
        )
    try:
        instante = datetime.fromisoformat(documento["validated_at_utc"])
    except (TypeError, ValueError) as erro:
        raise BackupPreAtualizacaoError(
            "A evidência de backup possui data inválida."
        ) from erro
    if instante.tzinfo is None:
        raise BackupPreAtualizacaoError(
            "A evidência de backup não identifica o instante UTC."
        )
    if instante.utcoffset() != datetime.now(UTC).utcoffset():
        raise BackupPreAtualizacaoError(
            "A evidência de backup não utiliza UTC."
        )
    estado_diario = inspecionar_diario_atualizacao(contexto, operacao_id)
    if any(
        documento[campo] != estado_diario[campo]
        for campo in (
            "package_id",
            "build_id",
            "application_version_source",
            "schema_version_source",
        )
    ):
        raise BackupPreAtualizacaoError(
            "A evidência de backup diverge do diário administrativo."
        )
    caminho_backup = diretorio / NOME_BACKUP_ATUALIZACAO
    tamanho, resumo = _medir_backup_publicado(caminho_backup)
    if tamanho != documento["size_bytes"] or resumo != documento["sha256"]:
        raise BackupPreAtualizacaoError(
            "O arquivo de backup diverge da evidência administrativa."
        )
    _validar_backup_sqlite_atualizacao(
        caminho_backup,
        documento["schema_version_source"],
    )
    return EvidenciaBackupPreAtualizacao(
        operacao_id=operacao_id,
        instalacao_id=contexto.instalacao_id,
        caminho_backup=caminho_backup,
        tamanho_bytes=tamanho,
        sha256=resumo,
        versao_schema=documento["schema_version_source"],
    )


def inspecionar_evidencia_migracao_coordenada(
    contexto: ContextoInstalacao,
    operacao_id: str,
) -> EvidenciaMigracaoCoordenada:
    """Revalida a evidência e o banco final sem confiar na execução anterior."""
    _validar_uuid(operacao_id)
    diretorio_operacao = (
        _raiz_coordenador(contexto) / "operations" / operacao_id
    )
    diretorio = diretorio_operacao / NOME_DIRETORIO_MIGRACAO
    try:
        _validar_area_sob_raiz(contexto.caminhos.administrativo, diretorio)
    except StagingAtualizacaoError as erro:
        raise MigracaoCoordenadaError(
            "A evidência de migração foi redirecionada."
        ) from erro
    documento = _ler_json_canonico_protegido(
        diretorio / NOME_EVIDENCIA_MIGRACAO
    )
    try:
        tentativa = _ler_json_canonico_protegido(
            diretorio / NOME_TENTATIVA_MIGRACAO
        )
    except DiarioAtualizacaoError as erro:
        raise MigracaoCoordenadaError(
            "A tentativa documentada da migração está ausente ou corrompida."
        ) from erro
    if (
        frozenset(documento) != _CAMPOS_EVIDENCIA_MIGRACAO
        or documento.get("contract_version")
        != CONTRATO_EVIDENCIA_MIGRACAO_VERSAO
        or documento.get("operation_id") != operacao_id
        or documento.get("product_id") != contexto.produto_id
        or documento.get("environment_id") != contexto.ambiente_id
        or documento.get("installation_id") != contexto.instalacao_id
        or documento.get("backup_evidence_file")
        != f"{NOME_DIRETORIO_BACKUP_ATUALIZACAO}/{NOME_EVIDENCIA_BACKUP}"
        or not _sha256_valido(documento.get("backup_sha256"))
        or isinstance(documento.get("backup_size_bytes"), bool)
        or not isinstance(documento.get("backup_size_bytes"), int)
        or documento["backup_size_bytes"] <= 0
        or any(
            isinstance(documento.get(campo), bool)
            or not isinstance(documento.get(campo), int)
            or documento[campo] < 0
            for campo in ("schema_version_source", "schema_version_target")
        )
        or not isinstance(documento.get("migration_ids_applied"), list)
        or any(
            not isinstance(item, str) or not item
            for item in documento.get("migration_ids_applied", ())
        )
        or len(set(documento.get("migration_ids_applied", ())))
        != len(documento.get("migration_ids_applied", ()))
        or documento.get("integrity_check") != "ok"
        or documento.get("foreign_key_check") != "ok"
        or documento.get("strict_schema_validated") is not True
        or documento.get("installation_identity_preserved") is not True
        or not all(
            isinstance(documento.get(campo), str) and documento[campo]
            for campo in (
                "package_id",
                "build_id",
                "application_version_source",
                "validated_at_utc",
            )
        )
    ):
        raise MigracaoCoordenadaError(
            "A evidência de migração é estruturalmente inválida."
        )
    if (
        frozenset(tentativa) != _CAMPOS_TENTATIVA_MIGRACAO
        or tentativa.get("contract_version")
        != CONTRATO_EVIDENCIA_MIGRACAO_VERSAO
        or tentativa.get("operation_id") != operacao_id
        or tentativa.get("product_id") != contexto.produto_id
        or tentativa.get("environment_id") != contexto.ambiente_id
        or tentativa.get("installation_id") != contexto.instalacao_id
        or not _sha256_valido(tentativa.get("backup_sha256"))
        or isinstance(tentativa.get("backup_size_bytes"), bool)
        or not isinstance(tentativa.get("backup_size_bytes"), int)
        or tentativa["backup_size_bytes"] <= 0
        or any(
            isinstance(tentativa.get(campo), bool)
            or not isinstance(tentativa.get(campo), int)
            or tentativa[campo] < 0
            for campo in ("schema_version_source", "schema_version_target")
        )
        or not isinstance(tentativa.get("migration_ids_planned"), list)
        or any(
            not isinstance(item, str) or not item
            for item in tentativa.get("migration_ids_planned", ())
        )
        or len(set(tentativa.get("migration_ids_planned", ())))
        != len(tentativa.get("migration_ids_planned", ()))
        or not all(
            isinstance(tentativa.get(campo), str) and tentativa[campo]
            for campo in (
                "package_id",
                "build_id",
                "update_policy_id",
                "homologation_reference",
                "recorded_at_utc",
            )
        )
    ):
        raise MigracaoCoordenadaError(
            "A tentativa documentada da migração é estruturalmente inválida."
        )
    _validar_instante_utc(
        documento["validated_at_utc"],
        MigracaoCoordenadaError,
        "A evidência de migração possui data inválida.",
    )
    _validar_instante_utc(
        tentativa["recorded_at_utc"],
        MigracaoCoordenadaError,
        "A tentativa documentada da migração possui data inválida.",
    )
    estado = inspecionar_diario_atualizacao(contexto, operacao_id)
    if any(
        documento[campo] != estado[campo]
        for campo in (
            "package_id",
            "build_id",
            "application_version_source",
            "schema_version_source",
        )
    ):
        raise MigracaoCoordenadaError(
            "A evidência de migração diverge do diário administrativo."
        )
    if (
        any(
            tentativa[campo] != documento[campo]
            for campo in (
                "operation_id",
                "product_id",
                "environment_id",
                "installation_id",
                "package_id",
                "build_id",
                "schema_version_source",
                "schema_version_target",
                "backup_sha256",
                "backup_size_bytes",
            )
        )
        or tentativa["migration_ids_planned"]
        != documento["migration_ids_applied"]
    ):
        raise MigracaoCoordenadaError(
            "A tentativa documentada diverge da evidência final da migração."
        )
    try:
        pacote = verificar_pacote_assinado(
            diretorio_operacao / "staging",
            contexto=contexto,
            versao_aplicativo_origem=documento["application_version_source"],
            versao_schema_origem=documento["schema_version_source"],
        )
    except ManifestoPacoteError as erro:
        raise MigracaoCoordenadaError(
            "O pacote vinculado à evidência não pôde ser autenticado novamente."
        ) from erro
    if (
        pacote.pacote_id != documento["package_id"]
        or pacote.build_id != documento["build_id"]
        or pacote.versao_schema_destino != documento["schema_version_target"]
        or pacote.politica_atualizacao_id != tentativa["update_policy_id"]
        or pacote.referencia_homologacao
        != tentativa["homologation_reference"]
        or pacote.identificadores_migracao
        != tuple(tentativa["migration_ids_planned"])
        or pacote.migracoes_schema_presentes
        != bool(tentativa["migration_ids_planned"])
    ):
        raise MigracaoCoordenadaError(
            "A tentativa documentada diverge do pacote assinado."
        )
    backup = inspecionar_evidencia_backup_pre_atualizacao(contexto, operacao_id)
    if (
        documento["backup_sha256"] != backup.sha256
        or documento["backup_size_bytes"] != backup.tamanho_bytes
        or tentativa["backup_sha256"] != backup.sha256
        or tentativa["backup_size_bytes"] != backup.tamanho_bytes
    ):
        raise MigracaoCoordenadaError(
            "A evidência de migração diverge do backup obrigatório."
        )
    _validar_banco_pos_migracao(
        contexto.caminhos.banco,
        documento["schema_version_target"],
    )
    validar_identidade_comercial_para_manutencao(contexto)
    return EvidenciaMigracaoCoordenada(
        operacao_id=operacao_id,
        instalacao_id=contexto.instalacao_id,
        versao_origem=documento["schema_version_source"],
        versao_destino=documento["schema_version_target"],
        migracoes_aplicadas=tuple(documento["migration_ids_applied"]),
        backup_sha256=documento["backup_sha256"],
        validada_em_utc=documento["validated_at_utc"],
    )


def _validar_plano_migracao_assinado(
    plano,
    pacote: ResultadoVerificacaoPacote,
    versao_origem: int,
    versao_destino: int,
) -> None:
    if (
        plano.banco_novo
        or plano.versao_inicial != versao_origem
        or plano.versao_alvo != versao_destino
    ):
        raise MigracaoCoordenadaError(
            "O plano T58 diverge das versões assinadas."
        )
    identificadores = tuple(item.identificador for item in plano.migracoes)
    if not identificadores:
        if (
            versao_origem != versao_destino
            or pacote.migracoes_schema_presentes
            or pacote.identificadores_migracao
            or pacote.politica_atualizacao_id
            not in POLITICAS_SEM_MIGRACAO_RECONHECIDAS
            or pacote.compatibilidade_declarada is not True
            or not pacote.referencia_homologacao
        ):
            raise MigracaoCoordenadaError(
                "O caminho sem migração não foi autorizado explicitamente."
            )
        return
    if (
        versao_origem >= versao_destino
        or not pacote.migracoes_schema_presentes
        or pacote.identificadores_migracao != identificadores
        or not plano.proxima_etapa_atualizacao_autorizada
    ):
        raise MigracaoCoordenadaError(
            "A rota de migração não está implementada e homologada no T58."
        )


def _validar_banco_pos_migracao(caminho: Path, versao_destino: int) -> dict:
    conexao = None
    try:
        estado = os.lstat(caminho)
        atributos = getattr(estado, "st_file_attributes", 0)
        if (
            not stat.S_ISREG(estado.st_mode)
            or estado.st_nlink != 1
            or bool(
                atributos & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            )
        ):
            raise OSError
        uri = caminho.resolve(strict=True).as_posix()
        conexao = sqlite3.connect(f"file:{uri}?mode=ro", uri=True)
        conexao.execute("PRAGMA query_only = ON")
        integridade = tuple(
            linha[0]
            for linha in conexao.execute("PRAGMA integrity_check").fetchall()
        )
        if integridade != ("ok",):
            raise MigracaoCoordenadaError(
                "A integridade do banco final não foi comprovada."
            )
        if conexao.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise MigracaoCoordenadaError(
                "O banco final possui relacionamentos inválidos."
            )
        versao = int(conexao.execute("PRAGMA user_version").fetchone()[0])
        if versao != versao_destino:
            raise MigracaoCoordenadaError(
                "A versão final diverge do destino assinado."
            )
        validar_estrutura_versao(conexao, versao_destino, estrita=True)
    except MigracaoCoordenadaError:
        raise
    except (OSError, sqlite3.DatabaseError, MigracaoError) as erro:
        raise MigracaoCoordenadaError(
            "O banco final não pôde ser validado independentemente."
        ) from erro
    finally:
        if conexao is not None:
            conexao.close()
    return {
        "integrity_check": "ok",
        "foreign_key_check": "ok",
        "strict_schema_validated": True,
    }


def _resumir_identidade_instalacao(
    contexto: ContextoInstalacao,
) -> tuple[int, str]:
    caminho = contexto.caminhos.descritor_identidade
    try:
        estado = os.lstat(caminho)
        atributos = getattr(estado, "st_file_attributes", 0)
        if (
            not stat.S_ISREG(estado.st_mode)
            or estado.st_nlink != 1
            or estado.st_size <= 0
            or bool(
                atributos & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            )
        ):
            raise OSError
        resumo = hashlib.sha256(caminho.read_bytes()).hexdigest()
    except OSError as erro:
        raise MigracaoCoordenadaError(
            "A identidade da instalação não pôde ser preservada."
        ) from erro
    return estado.st_size, resumo


def _publicar_tentativa_migracao(
    diario: _DiarioAtualizacao,
    diretorio: Path,
    versao_origem: int,
    versao_destino: int,
    migracoes: tuple[str, ...],
    backup: EvidenciaBackupPreAtualizacao,
    pacote: ResultadoVerificacaoPacote,
) -> Path:
    instante = _instante_utc(diario.agora(), MigracaoCoordenadaError)
    documento = {
        "contract_version": CONTRATO_EVIDENCIA_MIGRACAO_VERSAO,
        "operation_id": diario.operacao_id,
        "product_id": diario.contexto.produto_id,
        "environment_id": diario.contexto.ambiente_id,
        "installation_id": diario.contexto.instalacao_id,
        "package_id": diario.pacote_id,
        "build_id": diario.build_id,
        "schema_version_source": versao_origem,
        "schema_version_target": versao_destino,
        "migration_ids_planned": list(migracoes),
        "update_policy_id": pacote.politica_atualizacao_id,
        "homologation_reference": pacote.referencia_homologacao,
        "backup_sha256": backup.sha256,
        "backup_size_bytes": backup.tamanho_bytes,
        "recorded_at_utc": instante,
    }
    caminho = diretorio / NOME_TENTATIVA_MIGRACAO
    _publicar_bytes_novo(caminho, serializar_json_canonico(documento) + b"\n")
    return caminho


def _publicar_evidencia_migracao(
    diario: _DiarioAtualizacao,
    diretorio: Path,
    versao_origem: int,
    versao_destino: int,
    migracoes: tuple[str, ...],
    backup: EvidenciaBackupPreAtualizacao,
    verificacoes: dict,
) -> Path:
    documento = {
        "contract_version": CONTRATO_EVIDENCIA_MIGRACAO_VERSAO,
        "operation_id": diario.operacao_id,
        "product_id": diario.contexto.produto_id,
        "environment_id": diario.contexto.ambiente_id,
        "installation_id": diario.contexto.instalacao_id,
        "package_id": diario.pacote_id,
        "build_id": diario.build_id,
        "application_version_source": diario.versao_aplicativo_origem,
        "schema_version_source": versao_origem,
        "schema_version_target": versao_destino,
        "migration_ids_applied": list(migracoes),
        "backup_evidence_file": (
            f"{NOME_DIRETORIO_BACKUP_ATUALIZACAO}/{NOME_EVIDENCIA_BACKUP}"
        ),
        "backup_sha256": backup.sha256,
        "backup_size_bytes": backup.tamanho_bytes,
        "integrity_check": verificacoes["integrity_check"],
        "foreign_key_check": verificacoes["foreign_key_check"],
        "strict_schema_validated": verificacoes["strict_schema_validated"],
        "installation_identity_preserved": True,
        "validated_at_utc": _instante_utc(
            diario.agora(),
            MigracaoCoordenadaError,
        ),
    }
    caminho = diretorio / NOME_EVIDENCIA_MIGRACAO
    _publicar_bytes_novo(caminho, serializar_json_canonico(documento) + b"\n")
    return caminho


def _registrar_falha_migracao(
    diretorio: Path,
    operacao_id: str,
    contexto: ContextoInstalacao,
    agora: Callable[[], datetime],
    etapa: str,
    codigo_erro: str,
    banco_pode_ter_mudado: bool,
    versao_origem: int | None,
    versao_destino: int | None,
    migracoes: tuple[str, ...],
) -> None:
    documento = {
        "contract_version": CONTRATO_EVIDENCIA_MIGRACAO_VERSAO,
        "operation_id": operacao_id,
        "product_id": contexto.produto_id,
        "environment_id": contexto.ambiente_id,
        "installation_id": contexto.instalacao_id,
        "stage": etapa,
        "error_code": codigo_erro[:120],
        "database_may_have_changed": banco_pode_ter_mudado,
        "schema_version_source": versao_origem,
        "schema_version_target": versao_destino,
        "migration_ids_planned": list(migracoes),
        "recorded_at_utc": _instante_utc(agora(), MigracaoCoordenadaError),
    }
    _publicar_bytes_novo(
        diretorio / NOME_FALHA_MIGRACAO,
        serializar_json_canonico(documento) + b"\n",
    )


def _instante_utc(instante: datetime, erro_tipo: type[Exception]) -> str:
    if instante.tzinfo is None:
        raise erro_tipo("O relógio administrativo deve informar UTC.")
    return instante.astimezone(UTC).isoformat()


def _validar_instante_utc(
    valor: object,
    erro_tipo: type[Exception],
    mensagem: str,
) -> None:
    try:
        instante = datetime.fromisoformat(valor)
    except (TypeError, ValueError) as erro:
        raise erro_tipo(mensagem) from erro
    if instante.tzinfo is None or instante.utcoffset() != datetime.now(UTC).utcoffset():
        raise erro_tipo(mensagem)


def _notificar_etapa_migracao(
    callback: Callable[[str], None] | None,
    etapa: str,
) -> None:
    if callback is not None:
        callback(etapa)


def _selecionar_operacao_exclusiva(
    contexto: ContextoInstalacao,
    operacoes: Path,
    operacao_id: str,
    verificar_acl: Callable[[Path, str], dict],
) -> Path:
    try:
        entradas = tuple(operacoes.iterdir())
    except OSError as erro:
        raise BackupPreAtualizacaoError(
            "O histórico de operações não pôde ser inspecionado."
        ) from erro
    if len(entradas) == 1 and entradas[0].name != operacao_id:
        _bloquear_por_operacoes_existentes(
            contexto,
            operacoes,
            entradas,
            verificar_acl,
        )
    if len(entradas) != 1 or not entradas[0].is_dir():
        _publicar_bloqueio_historico_ambiguo(
            contexto,
            CAUSA_OPERACOES_AMBIGUAS,
        )
        raise BackupPreAtualizacaoError(
            "A operação solicitada está ausente ou o histórico é ambíguo."
        )
    _validar_area_sob_raiz(operacoes, entradas[0])
    return entradas[0]


def _carregar_diario_existente(
    contexto: ContextoInstalacao,
    diretorio: Path,
    estado: dict,
    agora: Callable[[], datetime],
) -> _DiarioAtualizacao:
    return _DiarioAtualizacao(
        contexto=contexto,
        operacao_id=estado["operation_id"],
        diretorio=diretorio,
        estado=EstadoAtualizacao(estado["state"]),
        sequencia=estado["sequence"],
        ultimo_hash=estado["last_event_sha256"],
        versao_aplicativo_origem=estado["application_version_source"],
        versao_schema_origem=estado["schema_version_source"],
        agora=agora,
        pacote_id=estado["package_id"],
        build_id=estado["build_id"],
    )


def _validar_backup_sqlite_atualizacao(
    caminho: Path,
    versao_esperada: int,
) -> None:
    plano = inspecionar_migracao(caminho)
    if plano.versao_inicial != versao_esperada:
        raise BackupPreAtualizacaoError(
            "A cópia SQLite não preservou a versão esperada do schema."
        )


def _validar_origem_sqlite_administrativa(
    contexto: ContextoInstalacao,
) -> None:
    banco = contexto.caminhos.banco
    auxiliares = (
        banco,
        banco.with_name(f"{banco.name}-wal"),
        banco.with_name(f"{banco.name}-shm"),
    )
    for indice, caminho in enumerate(auxiliares):
        if indice > 0 and not caminho.exists() and not caminho.is_symlink():
            continue
        try:
            _validar_area_sob_raiz(contexto.caminhos.dados, caminho)
            estado = os.lstat(caminho)
            atributos = getattr(estado, "st_file_attributes", 0)
            if (
                not stat.S_ISREG(estado.st_mode)
                or estado.st_nlink != 1
                or bool(
                    atributos
                    & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
                )
            ):
                raise OSError
        except (OSError, StagingAtualizacaoError) as erro:
            raise BackupPreAtualizacaoError(
                "A origem SQLite está ausente ou possui redirecionamento indevido."
            ) from erro


def _publicar_evidencia_backup(
    diario: _DiarioAtualizacao,
    caminho_backup: Path,
    versao_schema: int,
) -> Path:
    tamanho, resumo = _medir_backup_publicado(caminho_backup)
    instante = diario.agora()
    if instante.tzinfo is None:
        raise BackupPreAtualizacaoError(
            "O relógio administrativo deve informar UTC."
        )
    documento = {
        "contract_version": CONTRATO_EVIDENCIA_BACKUP_VERSAO,
        "operation_id": diario.operacao_id,
        "product_id": diario.contexto.produto_id,
        "environment_id": diario.contexto.ambiente_id,
        "installation_id": diario.contexto.instalacao_id,
        "package_id": diario.pacote_id,
        "build_id": diario.build_id,
        "application_version_source": diario.versao_aplicativo_origem,
        "schema_version_source": versao_schema,
        "backup_file": NOME_BACKUP_ATUALIZACAO,
        "size_bytes": tamanho,
        "sha256": resumo,
        "validated_at_utc": instante.astimezone(UTC).isoformat(),
    }
    caminho = caminho_backup.parent / NOME_EVIDENCIA_BACKUP
    _publicar_bytes_novo(
        caminho,
        serializar_json_canonico(documento) + b"\n",
    )
    return caminho


def _medir_backup_publicado(caminho: Path) -> tuple[int, str]:
    try:
        estado = os.lstat(caminho)
        atributos = getattr(estado, "st_file_attributes", 0)
        if (
            not stat.S_ISREG(estado.st_mode)
            or estado.st_nlink != 1
            or estado.st_size <= 0
            or bool(
                atributos & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            )
        ):
            raise OSError
        resumo = hashlib.sha256()
        with caminho.open("rb") as arquivo:
            for bloco in iter(lambda: arquivo.read(1024 * 1024), b""):
                resumo.update(bloco)
    except OSError as erro:
        raise BackupPreAtualizacaoError(
            "O backup publicado não é um arquivo administrativo seguro."
        ) from erro
    return estado.st_size, resumo.hexdigest()


def _sha256_valido(valor: object) -> bool:
    return (
        isinstance(valor, str)
        and len(valor) == 64
        and all(caractere in "0123456789abcdef" for caractere in valor)
    )


def _notificar_etapa_backup(
    callback: Callable[[str], None] | None,
    etapa: str,
) -> None:
    if callback is not None:
        callback(etapa)


def _bloquear_por_operacoes_existentes(
    contexto: ContextoInstalacao,
    operacoes: Path,
    entradas: tuple[Path, ...],
    verificar_acl: Callable[[Path, str], dict],
) -> None:
    contrato = obter_contrato_acl(contexto)
    if len(entradas) == 1:
        diretorio = entradas[0]
        try:
            operacao_id = diretorio.name
            _validar_uuid(operacao_id)
            if operacao_id != str(UUID(operacao_id)) or not diretorio.is_dir():
                raise ValueError
            eventos = diretorio / "events"
            staging = diretorio / "staging"
            for caminho in (diretorio, eventos, staging):
                _validar_area_sob_raiz(operacoes, caminho)
                _comprovar_acl_administrativa(
                    caminho,
                    contrato.grupo_operadores,
                    False,
                    verificar_acl,
                )
            estado = inspecionar_diario_atualizacao(
                contexto,
                operacao_id,
                validar_estado_manutencao=False,
            )
            estado_comprovado = EstadoAtualizacao(estado["state"])
        except Exception:
            _publicar_bloqueio_historico_ambiguo(
                contexto,
                CAUSA_OPERACOES_AMBIGUAS,
            )
            raise StagingAtualizacaoError(
                "A operação administrativa anterior está órfã ou inconsistente."
            )
        _publicar_bloqueio_operacao_existente(
            contexto,
            operacao_id,
            estado_comprovado,
        )
        raise StagingAtualizacaoError(
            "Existe uma operação administrativa anterior válida aguardando revisão."
        )
    _publicar_bloqueio_historico_ambiguo(
        contexto,
        CAUSA_OPERACOES_AMBIGUAS,
    )
    raise StagingAtualizacaoError(
        "Existem múltiplas operações administrativas sem resolução inequívoca."
    )


def _validar_estrutura_evento(
    evento: dict,
    indice: int,
    anterior: EstadoAtualizacao | None,
) -> EstadoAtualizacao:
    try:
        atual = EstadoAtualizacao(evento["state"])
        instante = datetime.fromisoformat(evento["timestamp_utc"])
    except (KeyError, TypeError, ValueError) as erro:
        raise DiarioAtualizacaoError(
            "Um evento administrativo possui estrutura inválida."
        ) from erro
    if (
        isinstance(evento["contract_version"], bool)
        or not isinstance(evento["contract_version"], int)
        or isinstance(evento["sequence"], bool)
        or not isinstance(evento["sequence"], int)
        or any(
            not isinstance(evento[campo], str) or not evento[campo]
            for campo in (
                "operation_id",
                "product_id",
                "environment_id",
                "installation_id",
                "state",
            )
        )
        or instante.tzinfo is None
        or not isinstance(evento["validation"], str)
        or not evento["validation"]
        or not isinstance(evento["application_version_source"], str)
        or not evento["application_version_source"]
        or isinstance(evento["schema_version_source"], bool)
        or not isinstance(evento["schema_version_source"], int)
        or evento["schema_version_source"] < 0
        or not isinstance(evento["environment"], str)
        or (
            evento["error_code"] is not None
            and (
                not isinstance(evento["error_code"], str)
                or not evento["error_code"]
                or len(evento["error_code"]) > 120
            )
        )
    ):
        raise DiarioAtualizacaoError(
            "Um evento administrativo possui estrutura inválida."
        )
    if indice == 1:
        if atual is not EstadoAtualizacao.PREPARING or evento["previous_state"] is not None:
            raise DiarioAtualizacaoError(
                "O diário deve começar obrigatoriamente em PREPARING."
            )
    else:
        if anterior is None or anterior in {
            EstadoAtualizacao.COMPLETED,
            EstadoAtualizacao.RESTRICTED_MAINTENANCE,
        }:
            raise DiarioAtualizacaoError(
                "O diário possui eventos após um estado terminal."
            )
        if evento["previous_state"] != anterior.value:
            raise DiarioAtualizacaoError(
                "O estado anterior declarado pelo evento é divergente."
            )
        if atual not in TRANSICOES_ATUALIZACAO[anterior]:
            raise DiarioAtualizacaoError(
                "O diário contém uma transição administrativa não permitida."
            )
    pacote_id = evento["package_id"]
    build_id = evento["build_id"]
    pacote_identificado = pacote_id is not None or build_id is not None
    if pacote_identificado and (
        not isinstance(pacote_id, str)
        or not pacote_id
        or not isinstance(build_id, str)
        or not build_id
    ):
        raise DiarioAtualizacaoError(
            "Os identificadores do pacote são estruturalmente inválidos."
        )
    return atual


def _validar_estrutura_estado(estado: dict) -> None:
    try:
        instante = datetime.fromisoformat(estado["updated_at_utc"])
    except (KeyError, TypeError, ValueError) as erro:
        raise DiarioAtualizacaoError(
            "O estado corrente possui estrutura inválida."
        ) from erro
    if (
        frozenset(estado) != _CAMPOS_ESTADO
        or isinstance(estado["contract_version"], bool)
        or not isinstance(estado["contract_version"], int)
        or isinstance(estado["sequence"], bool)
        or not isinstance(estado["sequence"], int)
        or estado["sequence"] < 1
        or instante.tzinfo is None
        or any(
            not isinstance(estado[campo], str) or not estado[campo]
            for campo in (
                "operation_id",
                "product_id",
                "environment",
                "environment_id",
                "installation_id",
                "state",
                "last_event_sha256",
                "application_version_source",
            )
        )
        or len(estado["last_event_sha256"]) != 64
        or any(caractere not in "0123456789abcdef" for caractere in estado["last_event_sha256"])
        or isinstance(estado["schema_version_source"], bool)
        or not isinstance(estado["schema_version_source"], int)
        or estado["schema_version_source"] < 0
        or (
            (estado["package_id"] is None) != (estado["build_id"] is None)
        )
        or (
            estado["package_id"] is not None
            and (
                not isinstance(estado["package_id"], str)
                or not estado["package_id"]
                or not isinstance(estado["build_id"], str)
                or not estado["build_id"]
            )
        )
    ):
        raise DiarioAtualizacaoError(
            "O estado corrente possui estrutura inválida."
        )


def _identidade_evento(evento: dict) -> tuple[object, ...]:
    return (
        evento.get("product_id"),
        evento.get("environment"),
        evento.get("environment_id"),
        evento.get("installation_id"),
        evento.get("application_version_source"),
        evento.get("schema_version_source"),
    )


def _identidade_estado(estado: dict) -> tuple[object, ...]:
    return (
        estado.get("product_id"),
        estado.get("environment"),
        estado.get("environment_id"),
        estado.get("installation_id"),
        estado.get("application_version_source"),
        estado.get("schema_version_source"),
    )


def _iniciar_diario(
    contexto: ContextoInstalacao,
    operacao_id: str,
    diretorio: Path,
    versao_aplicativo: str,
    versao_schema: int,
    agora: Callable[[], datetime],
) -> _DiarioAtualizacao:
    diario = _DiarioAtualizacao(
        contexto,
        operacao_id,
        diretorio,
        EstadoAtualizacao.PREPARING,
        0,
        None,
        versao_aplicativo,
        versao_schema,
        agora,
    )
    _registrar_evento(diario, None, EstadoAtualizacao.PREPARING, "PRECONDITIONS_VERIFIED")
    return diario


def _transicionar(
    diario: _DiarioAtualizacao,
    destino: EstadoAtualizacao,
    validacao: str,
    *,
    pacote: ResultadoVerificacaoPacote | None = None,
    codigo_erro: str | None = None,
) -> None:
    if destino not in TRANSICOES_ATUALIZACAO[diario.estado]:
        raise DiarioAtualizacaoError("A transição administrativa não é permitida.")
    anterior = diario.estado
    if pacote is not None:
        diario.pacote_id = pacote.pacote_id
        diario.build_id = pacote.build_id
    _registrar_evento(
        diario,
        anterior,
        destino,
        validacao,
        codigo_erro=codigo_erro,
    )


def _registrar_evento(
    diario: _DiarioAtualizacao,
    anterior: EstadoAtualizacao | None,
    destino: EstadoAtualizacao,
    validacao: str,
    *,
    codigo_erro: str | None = None,
) -> None:
    instante = diario.agora()
    if instante.tzinfo is None:
        raise DiarioAtualizacaoError("O relógio administrativo deve informar UTC.")
    sequencia = diario.sequencia + 1
    evento = {
        "contract_version": CONTRATO_COORDENADOR_VERSAO,
        "operation_id": diario.operacao_id,
        "sequence": sequencia,
        "timestamp_utc": instante.astimezone(UTC).isoformat(),
        "product_id": diario.contexto.produto_id,
        "environment": diario.contexto.ambiente.value,
        "environment_id": diario.contexto.ambiente_id,
        "installation_id": diario.contexto.instalacao_id,
        "previous_state": anterior.value if anterior is not None else None,
        "state": destino.value,
        "validation": validacao,
        "previous_event_sha256": diario.ultimo_hash,
        "application_version_source": diario.versao_aplicativo_origem,
        "schema_version_source": diario.versao_schema_origem,
        "package_id": diario.pacote_id,
        "build_id": diario.build_id,
        "error_code": codigo_erro[:120] if codigo_erro else None,
    }
    conteudo = serializar_json_canonico(evento) + b"\n"
    _publicar_bytes_novo(
        diario.diretorio / "events" / f"{sequencia:06d}.json",
        conteudo,
    )
    hash_evento = hashlib.sha256(conteudo).hexdigest()
    estado = {
        "contract_version": CONTRATO_COORDENADOR_VERSAO,
        "operation_id": diario.operacao_id,
        "product_id": diario.contexto.produto_id,
        "environment": diario.contexto.ambiente.value,
        "environment_id": diario.contexto.ambiente_id,
        "installation_id": diario.contexto.instalacao_id,
        "state": destino.value,
        "sequence": sequencia,
        "last_event_sha256": hash_evento,
        "application_version_source": diario.versao_aplicativo_origem,
        "schema_version_source": diario.versao_schema_origem,
        "package_id": diario.pacote_id,
        "build_id": diario.build_id,
        "updated_at_utc": instante.astimezone(UTC).isoformat(),
    }
    _substituir_json(diario.diretorio / "state.json", estado)
    diario.estado = destino
    diario.sequencia = sequencia
    diario.ultimo_hash = hash_evento


def _obter_origem_confiavel(contexto: ContextoInstalacao) -> tuple[str, int]:
    identificacao = obter_identificacao_aplicativo()
    plano = inspecionar_migracao(contexto.caminhos.banco)
    return identificacao.versao, plano.versao_inicial


def _preparar_area_administrativa(
    contexto: ContextoInstalacao,
    verificar_acl: Callable[[Path, str], dict],
) -> tuple[Path, Path]:
    contrato = obter_contrato_acl(contexto)
    _validar_area_sob_raiz(
        contexto.caminhos.raiz_ambiente,
        contexto.caminhos.administrativo,
    )
    administrativo = contexto.caminhos.administrativo.resolve(strict=True)
    if administrativo not in tuple(
        caminho.resolve(strict=True) for caminho in contrato.controle_administrativo
    ):
        raise StagingAtualizacaoError("A área administrativa não está protegida.")
    _comprovar_acl_administrativa(
        administrativo,
        contrato.grupo_operadores,
        True,
        verificar_acl,
    )
    raiz = _raiz_coordenador(contexto)
    operacoes = raiz / "operations"
    try:
        raiz.mkdir(exist_ok=True)
        operacoes.mkdir(exist_ok=True)
        _validar_area_sob_raiz(administrativo, raiz)
        _validar_area_sob_raiz(administrativo, operacoes)
    except OSError as erro:
        raise StagingAtualizacaoError(
            "A área administrativa de staging não pôde ser preparada."
        ) from erro
    for caminho in (raiz, operacoes):
        _comprovar_acl_administrativa(
            caminho,
            contrato.grupo_operadores,
            False,
            verificar_acl,
        )
    return raiz, operacoes


def _comprovar_acl_administrativa(
    caminho: Path,
    grupo_operadores: str,
    exigir_acl_protegida: bool,
    verificador: Callable[[Path, str], dict],
) -> None:
    try:
        resultado = verificador(caminho, grupo_operadores)
    except Exception as erro:
        raise StagingAtualizacaoError(
            "As permissões NTFS da área administrativa não puderam ser comprovadas."
        ) from erro
    if not isinstance(resultado, dict):
        raise StagingAtualizacaoError(
            "O verificador de permissões administrativas violou o contrato."
        )
    _validar_resultado_acl(resultado, exigir_acl_protegida)


def _validar_resultado_acl(resultado: dict, exigir_acl_protegida: bool) -> None:
    if (
        set(resultado) != {"protected", "owner_sid", "operators_sid", "rules"}
        or not isinstance(resultado["protected"], bool)
        or not isinstance(resultado["owner_sid"], str)
        or resultado["owner_sid"] not in {SID_SYSTEM, SID_ADMINISTRADORES}
        or not isinstance(resultado["operators_sid"], str)
        or not resultado["operators_sid"]
        or not isinstance(resultado["rules"], list)
        or (exigir_acl_protegida and not resultado["protected"])
    ):
        raise StagingAtualizacaoError(
            "A proteção da DACL administrativa não foi comprovada."
        )
    operadores = resultado["operators_sid"]
    system_total = False
    administradores_total = False
    operadores_leitura = False
    for regra in resultado["rules"]:
        if (
            not isinstance(regra, dict)
            or set(regra) != {
                "sid",
                "rights",
                "allow",
                "inherited",
                "inherit_only",
            }
            or not isinstance(regra["sid"], str)
            or isinstance(regra["rights"], bool)
            or not isinstance(regra["rights"], int)
            or not isinstance(regra["allow"], bool)
            or not isinstance(regra["inherited"], bool)
            or not isinstance(regra["inherit_only"], bool)
        ):
            raise StagingAtualizacaoError(
                "Uma regra da DACL administrativa é estruturalmente inválida."
            )
        sid = regra["sid"]
        direitos = regra["rights"] & 0xFFFFFFFF
        permitir = regra["allow"]
        somente_heranca = regra["inherit_only"]
        if permitir and sid not in {SID_SYSTEM, SID_ADMINISTRADORES} and (
            direitos & MASCARA_ESCRITA_CONTROLE
        ):
            raise StagingAtualizacaoError(
                "Uma identidade não autorizada possui escrita administrativa."
            )
        if permitir and not somente_heranca:
            if sid == SID_SYSTEM and direitos & DIREITO_CONTROLE_TOTAL == DIREITO_CONTROLE_TOTAL:
                system_total = True
            if sid == SID_ADMINISTRADORES and direitos & DIREITO_CONTROLE_TOTAL == DIREITO_CONTROLE_TOTAL:
                administradores_total = True
            if sid == operadores and direitos & DIREITO_LER_EXECUTAR == DIREITO_LER_EXECUTAR:
                operadores_leitura = True
        if not permitir and not somente_heranca:
            if sid in {SID_SYSTEM, SID_ADMINISTRADORES} and direitos & DIREITO_CONTROLE_TOTAL:
                raise StagingAtualizacaoError(
                    "A DACL nega direitos administrativos obrigatórios."
                )
            if sid == operadores and direitos & DIREITO_LER_EXECUTAR:
                raise StagingAtualizacaoError(
                    "A DACL nega a leitura operacional obrigatória."
                )
    if not system_total or not administradores_total or not operadores_leitura:
        raise StagingAtualizacaoError(
            "Os direitos administrativos obrigatórios não foram comprovados."
        )


def _verificar_acl_administrativa_windows(
    caminho: Path,
    grupo_operadores: str,
) -> dict:
    """Lê a DACL efetiva sem alterar permissões do sistema."""
    if sys.platform != "win32":
        raise OSError("A inspeção NTFS só está disponível no Windows.")
    powershell = _powershell_windows_sistema()
    script = r"""
$ErrorActionPreference = 'Stop'
$Path = [Environment]::GetEnvironmentVariable('SISTEMA_PDV_ACL_PATH', 'Process')
$Operators = [Environment]::GetEnvironmentVariable('SISTEMA_PDV_ACL_OPERATORS', 'Process')
$acl = Get-Acl -LiteralPath $Path
$ownerSid = $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value
$operatorsSid = ([Security.Principal.NTAccount]::new($Operators)).Translate([Security.Principal.SecurityIdentifier]).Value
$rules = @()
foreach ($rule in $acl.Access) {
    $sid = $rule.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value
    $rules += [ordered]@{
        sid = $sid
        rights = [int64]$rule.FileSystemRights
        allow = $rule.AccessControlType -eq [Security.AccessControl.AccessControlType]::Allow
        inherited = [bool]$rule.IsInherited
        inherit_only = (($rule.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) -ne 0)
    }
}
[ordered]@{
    protected = [bool]$acl.AreAccessRulesProtected
    owner_sid = $ownerSid
    operators_sid = $operatorsSid
    rules = $rules
} | ConvertTo-Json -Compress -Depth 4
"""
    ambiente_processo = os.environ.copy()
    ambiente_processo["SISTEMA_PDV_ACL_PATH"] = os.fspath(caminho)
    ambiente_processo["SISTEMA_PDV_ACL_OPERATORS"] = grupo_operadores
    concluido = subprocess.run(
        [
            os.fspath(powershell),
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            script,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env=ambiente_processo,
    )
    if concluido.returncode != 0:
        raise OSError("A DACL administrativa não atende ao contrato comercial.")
    try:
        resultado = json.loads(concluido.stdout)
    except (json.JSONDecodeError, RecursionError) as erro:
        raise OSError("A inspeção da DACL produziu resultado inválido.") from erro
    if not isinstance(resultado, dict):
        raise OSError("A inspeção da DACL produziu resultado inválido.")
    return resultado


def _powershell_windows_sistema() -> Path:
    buffer = ctypes.create_unicode_buffer(32768)
    tamanho = ctypes.windll.kernel32.GetWindowsDirectoryW(buffer, len(buffer))
    if tamanho <= 0 or tamanho >= len(buffer):
        raise OSError("O diretório do Windows não pôde ser localizado.")
    executavel = Path(buffer.value) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if not executavel.is_file():
        raise OSError("O Windows PowerShell do sistema não está disponível.")
    return executavel


def _raiz_coordenador(contexto: ContextoInstalacao) -> Path:
    return contexto.caminhos.administrativo / "update-coordinator"


def _validar_area_sob_raiz(raiz: Path, caminho: Path) -> None:
    try:
        raiz_lexica = Path(os.path.abspath(os.fspath(raiz)))
        caminho_lexico = Path(os.path.abspath(os.fspath(caminho)))
        relativo = caminho_lexico.relative_to(raiz_lexica)
        atual = raiz_lexica
        for componente in (None, *relativo.parts):
            if componente is not None:
                atual = atual / componente
            estado = os.lstat(atual)
            atributos = getattr(estado, "st_file_attributes", 0)
            if (
                stat.S_ISLNK(estado.st_mode)
                or bool(
                    atributos
                    & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
                )
                or (hasattr(atual, "is_junction") and atual.is_junction())
            ):
                raise OSError
        raiz_resolvida = raiz_lexica.resolve(strict=True)
        caminho_resolvido = caminho_lexico.resolve(strict=True)
        caminho_resolvido.relative_to(raiz_resolvida)
    except (OSError, ValueError, RuntimeError) as erro:
        raise StagingAtualizacaoError(
            "A área administrativa contém redirecionamento indevido."
        ) from erro


def _validar_origem_externa(
    origem_pacote: str | Path,
    contexto: ContextoInstalacao,
) -> Path:
    try:
        informada = Path(
            os.path.abspath(os.fspath(Path(origem_pacote).expanduser()))
        )
        estado = os.lstat(informada)
        atributos = getattr(estado, "st_file_attributes", 0)
        if (
            not stat.S_ISDIR(estado.st_mode)
            or stat.S_ISLNK(estado.st_mode)
            or bool(
                atributos & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            )
            or (hasattr(informada, "is_junction") and informada.is_junction())
        ):
            raise OSError
        origem = informada.resolve(strict=True)
        for raiz_proibida in (
            contexto.caminhos.raiz_ambiente,
            contexto.raiz_instalacao,
        ):
            try:
                origem.relative_to(raiz_proibida.resolve(strict=True))
            except ValueError:
                continue
            raise OSError
    except (OSError, RuntimeError) as erro:
        raise StagingAtualizacaoError(
            "O pacote deve vir de uma origem externa válida."
        ) from erro
    return origem


def _publicar_estado_manutencao(
    contexto: ContextoInstalacao,
    status: str,
    operacao_id: str,
    estado: EstadoAtualizacao,
) -> None:
    documento = {
        "contract_version": CONTRATO_MANUTENCAO_VERSAO,
        "product_id": contexto.produto_id,
        "environment_id": contexto.ambiente_id,
        "installation_id": contexto.instalacao_id,
        "status": status,
        "operation_id": operacao_id,
        "coordinator_state": estado.value,
    }
    _substituir_json(contexto.caminhos.estado_manutencao, documento)


def _publicar_bloqueio_operacao_existente(
    contexto: ContextoInstalacao,
    operacao_id: str,
    estado: EstadoAtualizacao,
) -> None:
    documento = {
        "contract_version": CONTRATO_MANUTENCAO_VERSAO,
        "product_id": contexto.produto_id,
        "environment_id": contexto.ambiente_id,
        "installation_id": contexto.instalacao_id,
        "status": STATUS_MANUTENCAO_RESTRITA,
        "operation_id": operacao_id,
        "coordinator_state": estado.value,
        "block_reason": CAUSA_OPERACAO_EXISTENTE,
    }
    _substituir_json(contexto.caminhos.estado_manutencao, documento)


def _publicar_bloqueio_historico_ambiguo(
    contexto: ContextoInstalacao,
    causa: str,
) -> None:
    documento = {
        "contract_version": CONTRATO_MANUTENCAO_VERSAO,
        "product_id": contexto.produto_id,
        "environment_id": contexto.ambiente_id,
        "installation_id": contexto.instalacao_id,
        "status": STATUS_MANUTENCAO_RESTRITA,
        "block_reason": causa,
    }
    _substituir_json(contexto.caminhos.estado_manutencao, documento)


def _substituir_json(caminho: Path, documento: dict) -> None:
    temporario = caminho.with_name(f".{caminho.name}.{uuid4().hex}.tmp")
    conteudo = serializar_json_canonico(documento) + b"\n"
    try:
        with temporario.open("xb") as arquivo:
            arquivo.write(conteudo)
            arquivo.flush()
            os.fsync(arquivo.fileno())
        for tentativa in range(3):
            try:
                os.replace(temporario, caminho)
                break
            except PermissionError:
                if tentativa == 2 or sys.platform != "win32":
                    raise
                time.sleep(0.01 * (tentativa + 1))
    except OSError as erro:
        raise DiarioAtualizacaoError(
            "O estado administrativo não pôde ser publicado."
        ) from erro
    finally:
        try:
            temporario.unlink(missing_ok=True)
        except OSError:
            pass


def _publicar_bytes_novo(caminho: Path, conteudo: bytes) -> None:
    temporario = caminho.with_name(f".{caminho.name}.{uuid4().hex}.tmp")
    try:
        with temporario.open("xb") as arquivo:
            arquivo.write(conteudo)
            arquivo.flush()
            os.fsync(arquivo.fileno())
        os.link(temporario, caminho)
    except FileExistsError as erro:
        raise DiarioAtualizacaoError(
            "Um evento administrativo não pode ser sobrescrito."
        ) from erro
    except OSError as erro:
        raise DiarioAtualizacaoError(
            "Um evento administrativo não pôde ser persistido."
        ) from erro
    finally:
        try:
            temporario.unlink(missing_ok=True)
        except OSError:
            pass


def _ler_json_canonico_protegido(caminho: Path) -> dict:
    try:
        estado = os.lstat(caminho)
        atributos = getattr(estado, "st_file_attributes", 0)
        if (
            not stat.S_ISREG(estado.st_mode)
            or estado.st_nlink != 1
            or estado.st_size > LIMITE_DIARIO
            or bool(
                atributos & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            )
        ):
            raise OSError
        conteudo = caminho.read_bytes()
        documento = json.loads(conteudo)
        if (
            not isinstance(documento, dict)
            or conteudo != serializar_json_canonico(documento) + b"\n"
        ):
            raise ValueError
    except (OSError, ValueError, json.JSONDecodeError, RecursionError) as erro:
        raise DiarioAtualizacaoError(
            "O diário administrativo está ausente, corrompido ou redirecionado."
        ) from erro
    return documento


def _exigir_administrador(verificador: Callable[[], bool]) -> None:
    try:
        autorizado = verificador()
    except Exception as erro:
        raise AutorizacaoCoordenadorError(
            "A elevação administrativa não pôde ser comprovada."
        ) from erro
    if autorizado is not True:
        raise AutorizacaoCoordenadorError(
            "A preparação exige um Administrador Windows elevado."
        )


def _exigir_aplicativo_encerrado(verificador: Callable[[], bool]) -> None:
    try:
        encerrado = verificador()
    except Exception as erro:
        raise ExclusividadeAtualizacaoError(
            "Não foi possível comprovar que o aplicativo está encerrado."
        ) from erro
    if encerrado is not True:
        raise ExclusividadeAtualizacaoError(
            "Feche o Sistema-PDV antes de preparar uma atualização."
        )


def _validar_uuid(valor: str) -> None:
    try:
        if str(UUID(valor)) != valor:
            raise ValueError
    except (ValueError, TypeError, AttributeError) as erro:
        raise CoordenadorAtualizacaoError(
            "O identificador da operação é inválido."
        ) from erro


def _notificar_transicao(
    gancho: Callable[[EstadoAtualizacao], None] | None,
    estado: EstadoAtualizacao,
) -> None:
    if gancho is not None:
        gancho(estado)


def _processo_windows_elevado() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def _nenhum_sistema_pdv_em_execucao() -> bool:
    if sys.platform != "win32":
        return False
    resultado = subprocess.run(
        [
            "tasklist.exe",
            "/FI",
            "IMAGENAME eq Sistema-PDV.exe",
            "/FO",
            "CSV",
            "/NH",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if resultado.returncode != 0:
        raise OSError("A enumeração de processos falhou.")
    atual = os.getpid()
    for colunas in csv.reader(resultado.stdout.splitlines()):
        if len(colunas) < 2 or colunas[0].casefold() != "sistema-pdv.exe":
            continue
        try:
            if int(colunas[1]) != atual:
                return False
        except ValueError as erro:
            raise OSError("A enumeração de processos é inválida.") from erro
    return True
