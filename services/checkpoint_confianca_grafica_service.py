"""Codec e inspeção documental do checkpoint gráfico T60-C.5D.4.3.3-B1."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
import hashlib
import hmac
from typing import Protocol

from services import confianca_grafica_service as grafica
from services.manifesto_pacote_service import serializar_json_canonico

DOMINIO_CHECKPOINT = b"Sistema-PDV:graphic-trust-checkpoint:v1\x00"
MAX_CHECKPOINT = 1024 * 1024
MAX_CONFIGURACAO = 4 * 1024
MAX_IDENTIDADES = 1024


class EstadoCheckpoint(str, Enum):
    INICIAL = "initial"
    CONFIRMADO = "confirmed"
    PENDENTE = "pending"
    INCOMPATIVEL = "incompatible"


@dataclass(frozen=True, slots=True)
class IdentidadeCheckpoint:
    installation_id: str
    product_id: str
    environment_id: str


@dataclass(frozen=True, slots=True)
class ProvaHorarioConfiavel:
    """Evidência já verificada pelo provedor para o desafio da sessão."""

    identidade: IdentidadeCheckpoint
    finalidade: str
    desafio: bytes
    utc: datetime
    utc_minimo: datetime
    utc_maximo: datetime
    valido_ate_monotonico_ns: int


class ProvedorHorarioConfiavel(Protocol):
    def obter_prova(
        self, identidade: IdentidadeCheckpoint, *, finalidade: str, desafio: bytes,
    ) -> ProvaHorarioConfiavel | None:
        """Retorna None se a fonte ou a comprovação estiver indisponível."""
        ...


@dataclass(frozen=True, slots=True)
class SnapshotCheckpointV1:
    historico: grafica.RegistroGraficoAutenticado
    registro_bytes: bytes
    envelope_bytes: bytes
    validated_at_utc: datetime
    validation_floor_utc: datetime
    last_confirmed_utc: datetime


@dataclass(frozen=True, slots=True)
class PendenciaCheckpointV1:
    operation_id: str
    candidate: SnapshotCheckpointV1


@dataclass(frozen=True, slots=True)
class CheckpointV1:
    identidade: IdentidadeCheckpoint
    root_config_sha256: str
    hmac_key_id: str
    estado: EstadoCheckpoint
    confirmado: SnapshotCheckpointV1 | None
    pendente: PendenciaCheckpointV1 | None


@dataclass(frozen=True, slots=True)
class InspecaoCheckpoint:
    estado: EstadoCheckpoint
    checkpoint: CheckpointV1 | None = None
    motivo: str | None = None


@dataclass(frozen=True, slots=True)
class ContextoLeituraCheckpoint:
    """Entradas obtidas do provisionamento por um chamador confiável."""

    identidade: IdentidadeCheckpoint
    configuracao_raiz: bytes
    hmac_key_id: str
    segredo: bytes = field(repr=False)


def _identidade(documento):
    return IdentidadeCheckpoint(
        *(grafica._uuid(documento[campo])
          for campo in ("installation_id", "product_id", "environment_id"))
    )


def _chave(documento):
    return grafica.ChavePublicaGrafica(
        grafica._texto(documento["key_id"]), grafica._base64(documento["public_key"], 32),
    )


def _chave_raiz(documento):
    return _chave(grafica._campos(documento, "key_id public_key"))


def _identidade_emissora(documento):
    grafica._campos(documento, "issuer_id key_id public_key")
    return grafica._texto(documento["issuer_id"]), _chave(documento)


def _raiz(contexto):
    grafica._exigir(type(contexto) is ContextoLeituraCheckpoint, "Contexto de leitura inválido.")
    grafica._exigir(type(contexto.identidade) is IdentidadeCheckpoint)
    grafica._exigir(type(contexto.segredo) is bytes and len(contexto.segredo) == 32)
    grafica._texto(contexto.hmac_key_id)
    doc = grafica._decodificar(contexto.configuracao_raiz, MAX_CONFIGURACAO)
    grafica._campos(
        doc, "schema_version installation_id product_id environment_id root_id root_generation "
        "minimum_sequence authorized_profiles keys hmac_key_id",
    )
    grafica._inteiro(doc["schema_version"], 1, 1)
    grafica._exigir(_identidade(doc) == contexto.identidade, "Identidade da raiz divergente.")
    grafica._exigir(doc["hmac_key_id"] == contexto.hmac_key_id, "Identificador HMAC divergente.")
    raiz = grafica.RaizGraficaConfiavel(
        grafica._texto(doc["root_id"]), grafica._inteiro(doc["root_generation"]),
        doc["product_id"], doc["environment_id"],
        keys=grafica._lista(doc["keys"], 3, _chave_raiz, minimo=3),
        minimum_sequence=grafica._inteiro(doc["minimum_sequence"]),
        authorized_profiles=grafica._lista(doc["authorized_profiles"], 1, grafica._perfil, minimo=1),
    )
    grafica._chaves_raiz(raiz)
    return raiz


def _bytes_embutidos(valor, limite):
    grafica._exigir(type(valor) is str and 0 < len(valor) <= 4 * ((limite + 2) // 3))
    tamanho = (len(valor) // 4) * 3 - (len(valor) - len(valor.rstrip("=")))
    grafica._exigir(0 < tamanho <= limite)
    return grafica._base64(valor, tamanho)


def _snapshot(doc, raiz, anterior=None, *, candidato=False):
    grafica._campos(
        doc, "sequence record_sha256 record_b64 root_signatures_b64 issuer_identities "
        "validated_at_utc validation_floor_utc last_confirmed_utc",
    )
    sequencia = grafica._inteiro(doc["sequence"])
    resumo = grafica._texto(doc["record_sha256"], grafica._HASH)
    registro = _bytes_embutidos(doc["record_b64"], grafica.MAX_REGISTRO)
    envelope = _bytes_embutidos(doc["root_signatures_b64"], grafica.MAX_ASSINATURAS_RAIZ)
    utc = grafica._instante(doc["validated_at_utc"])
    piso = grafica._instante(doc["validation_floor_utc"])
    ultimo = grafica._instante(doc["last_confirmed_utc"])
    grafica._exigir(ultimo >= max(utc, piso), "Piso UTC confirmado inconsistente.")
    identidades = grafica._lista(doc["issuer_identities"], MAX_IDENTIDADES, _identidade_emissora)
    grafica._ordenados_unicos(tuple(chave.key_id for _, chave in identidades))
    materiais = {chave.public_key for _, chave in identidades}
    grafica._exigir(len(materiais) == len(identidades), "Material emissor duplicado no histórico.")
    ids_raiz = {chave.key_id for chave in raiz.keys}
    materiais_raiz = {chave.public_key for chave in raiz.keys}
    grafica._exigir(
        ids_raiz.isdisjoint(chave.key_id for _, chave in identidades)
        and materiais_raiz.isdisjoint(materiais), "Histórico contém chave da raiz.",
    )
    historico = grafica.validar_registro_confianca_grafica(
        registro, envelope, raiz=raiz, horario=grafica.HorarioConfiavel(utc, piso),
        anterior=anterior.historico if anterior else None,
    )
    grafica._exigir(
        (sequencia, resumo) == (historico.registro.sequence, historico.sha256),
        "Sequência ou digest diverge do registro assinado.",
    )
    if candidato:
        esperada = anterior.historico.registro.sequence + 1 if anterior else raiz.minimum_sequence
        grafica._exigir(sequencia == esperada, "Sequência pendente fora da sucessão ordinária.")
        grafica._exigir(piso == (anterior.last_confirmed_utc if anterior else utc))
        grafica._exigir(identidades == historico.identidades_emissoras, "Histórico pendente divergente.")
    else:
        grafica._exigir(
            set(historico.identidades_emissoras) <= set(identidades),
            "Emissor do registro assinado diverge do histórico.",
        )
    historico = grafica.RegistroGraficoAutenticado(
        historico.registro, historico.sha256, raiz, identidades,
    )
    return SnapshotCheckpointV1(historico, registro, envelope, utc, piso, ultimo)


def _hmac(payload, segredo):
    mensagem = DOMINIO_CHECKPOINT + serializar_json_canonico(payload) + b"\n"
    return hmac.digest(segredo, mensagem, "sha256").hex()


def _ler(dados, contexto):
    raiz = _raiz(contexto)
    envelope = grafica._campos(
        grafica._decodificar(dados, MAX_CHECKPOINT), "payload hmac_sha256",
    )
    doc = envelope["payload"]
    autenticador = grafica._texto(envelope["hmac_sha256"], grafica._HASH)
    grafica._exigir(hmac.compare_digest(autenticador, _hmac(doc, contexto.segredo)), "HMAC inválido.")
    grafica._campos(
        doc, "schema_version state installation_id product_id environment_id "
        "root_config_sha256 hmac_key_id confirmed pending",
    )
    grafica._inteiro(doc["schema_version"], 1, 1)
    identidade = _identidade(doc)
    grafica._exigir(identidade == contexto.identidade, "Identidade do checkpoint divergente.")
    resumo_raiz = grafica._texto(doc["root_config_sha256"], grafica._HASH)
    grafica._exigir(resumo_raiz == hashlib.sha256(contexto.configuracao_raiz).hexdigest())
    grafica._exigir(doc["hmac_key_id"] == contexto.hmac_key_id)
    valor_estado = grafica._texto(doc["state"])
    grafica._exigir(valor_estado in ("initial", "confirmed", "pending"), "Estado desconhecido.")
    estado = EstadoCheckpoint(valor_estado)
    confirmado, pendente = doc["confirmed"], doc["pending"]
    grafica._exigir(
        (estado is EstadoCheckpoint.INICIAL and confirmado is None and pendente is None)
        or (estado is EstadoCheckpoint.CONFIRMADO and confirmado is not None and pendente is None)
        or (estado is EstadoCheckpoint.PENDENTE and pendente is not None),
        "Estado e snapshots incompatíveis.",
    )
    if confirmado is not None:
        confirmado = _snapshot(confirmado, raiz)
    if pendente is not None:
        grafica._campos(pendente, "operation_id candidate")
        pendente = PendenciaCheckpointV1(
            grafica._uuid(pendente["operation_id"]),
            _snapshot(pendente["candidate"], raiz, confirmado, candidato=True),
        )
    return CheckpointV1(identidade, resumo_raiz, contexto.hmac_key_id, estado, confirmado, pendente)


def inspecionar_checkpoint(
    dados: bytes | None, contexto: ContextoLeituraCheckpoint,
) -> InspecaoCheckpoint:
    """Autentica o documento histórico, sem consultar relógio ou gravar estado."""
    try:
        checkpoint = _ler(dados, contexto)
    except grafica.ContratoConfiancaGraficaError as erro:
        return InspecaoCheckpoint(EstadoCheckpoint.INCOMPATIVEL, motivo=str(erro))
    return InspecaoCheckpoint(checkpoint.estado, checkpoint)


def codificar_checkpoint(payload: dict, contexto: ContextoLeituraCheckpoint) -> bytes:
    """Codifica e autentica um payload válido em memória."""
    dados = serializar_json_canonico({
        "payload": payload, "hmac_sha256": _hmac(payload, contexto.segredo),
    }) + b"\n"
    _ler(dados, contexto)
    return dados
