"""Inspeção e validação documental B3, sem publicação de checkpoints."""

from __future__ import annotations

from base64 import b64encode
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from secrets import token_bytes
from time import monotonic_ns

from services import checkpoint_confianca_grafica_service as codec
from services import confianca_grafica_service as grafica
from services.manifesto_pacote_service import serializar_json_canonico

FINALIDADE = "graphic-trust-recovery:v1"
DOMINIO_AUTORIZACAO = b"Sistema-PDV:graphic-trust-recovery-authorization:v1\x00"
DOMINIO_RESERVA = b"Sistema-PDV:graphic-trust-recovery-reservation:v1\x00"
_MAX_EVIDENCIA = 8192


@dataclass(frozen=True, slots=True)
class SessaoRecuperacao:
    desafio: bytes
    inicio_monotonico_ns: int


@dataclass(frozen=True, slots=True)
class DocumentoAssinado:
    documento: bytes
    assinatura: bytes


@dataclass(frozen=True, slots=True)
class ChavesRecuperacaoProvisionadas:
    """Âncoras recebidas de uma fonte confiável, independente da evidência."""

    identidade: codec.IdentidadeCheckpoint
    root_config_sha256: str
    autoridade: grafica.ChavePublicaGrafica
    registro_externo: grafica.ChavePublicaGrafica


@dataclass(frozen=True, slots=True)
class FronteiraCheckpoint:
    sequence: int
    record_sha256: str
    history_sha256: str
    utc_floor: datetime


@dataclass(frozen=True, slots=True)
class InspecaoRecuperacao:
    estado: codec.EstadoCheckpoint
    motivo: str | None = None
    identidade: codec.IdentidadeCheckpoint | None = None
    root_config_sha256: str | None = None
    checkpoint_sha256: str | None = None
    operation_id: str | None = None
    confirmado: FronteiraCheckpoint | None = None
    candidato: FronteiraCheckpoint | None = None


@dataclass(frozen=True, slots=True)
class AutorizacaoRecuperacao:
    authorization_id: str
    issued_at_utc: datetime
    expires_at_utc: datetime


@dataclass(frozen=True, slots=True)
class ReservaRecuperacao:
    reservation_id: str
    revision: int
    utc_floor: datetime
    issued_at_utc: datetime
    expires_at_utc: datetime


@dataclass(frozen=True, slots=True)
class EvidenciasRecuperacaoValidadas:
    """Coerência documental da sessão. Não representa consumo nem recibo."""

    inspecao: InspecaoRecuperacao
    autorizacao: AutorizacaoRecuperacao
    reserva: ReservaRecuperacao
    valido_ate_monotonico_ns: int


def iniciar_sessao_recuperacao() -> SessaoRecuperacao:
    return SessaoRecuperacao(token_bytes(32), monotonic_ns())


def _fronteira(snapshot):
    if snapshot is None:
        return None
    historico = snapshot.historico
    registro = historico.registro
    conteudo = {
        "identities": [
            [emissor, chave.key_id, b64encode(chave.public_key).decode("ascii")]
            for emissor, chave in historico.identidades_emissoras
        ],
        "revoked_key_ids": registro.revoked_key_ids,
        "revoked_attestation_ids": registro.revoked_attestation_ids,
    }
    digest = sha256(serializar_json_canonico(conteudo) + b"\n").hexdigest()
    return FronteiraCheckpoint(registro.sequence, historico.sha256, digest, snapshot.last_confirmed_utc)


def _inspecionar(dados, provisionado):
    resultado = codec.inspecionar_checkpoint(dados, provisionado)
    checkpoint = resultado.checkpoint
    if checkpoint is None:
        return InspecaoRecuperacao(resultado.estado, motivo=resultado.motivo), None
    pendente = checkpoint.pendente
    return InspecaoRecuperacao(
        estado=resultado.estado, identidade=checkpoint.identidade,
        root_config_sha256=checkpoint.root_config_sha256,
        checkpoint_sha256=sha256(dados).hexdigest(),
        operation_id=pendente.operation_id if pendente else None,
        confirmado=_fronteira(checkpoint.confirmado),
        candidato=_fronteira(pendente.candidate) if pendente else None,
    ), checkpoint


def inspecionar_recuperacao(dados: bytes | None, provisionado: codec.ContextoLeituraCheckpoint) -> InspecaoRecuperacao:
    """Inspeção pura de bytes lidos pelo chamador. Não usa relógio ou provedor."""
    return _inspecionar(dados, provisionado)[0]


def _hash(valor):
    return grafica._texto(valor, grafica._HASH)


def _ler_fronteira(doc):
    grafica._campos(doc, "sequence record_sha256 history_sha256 utc_floor")
    return FronteiraCheckpoint(
        grafica._inteiro(doc["sequence"]), _hash(doc["record_sha256"]),
        _hash(doc["history_sha256"]), grafica._instante(doc["utc_floor"]),
    )


def _documento(evidencia, chave, dominio):
    grafica._exigir(type(evidencia) is DocumentoAssinado, "Evidência ausente.")
    grafica._exigir(type(evidencia.assinatura) is bytes and len(evidencia.assinatura) == 64,
                    "Assinatura inválida.")
    doc = grafica._decodificar(evidencia.documento, _MAX_EVIDENCIA)
    grafica._verificar_assinatura(
        grafica.AssinaturaGrafica(chave.key_id, evidencia.assinatura),
        chave.public_key, dominio, evidencia.documento,
    )
    return doc


def _validar_chaves(chaves, inspecao, historico):
    grafica._exigir(
        type(chaves) is ChavesRecuperacaoProvisionadas
        and chaves.identidade == inspecao.identidade
        and chaves.root_config_sha256 == inspecao.root_config_sha256,
        "Provisionamento de recuperação divergente.",
    )
    autoridades = (chaves.autoridade, chaves.registro_externo)
    for chave in autoridades:
        grafica._exigir(type(chave) is grafica.ChavePublicaGrafica)
        grafica._texto(chave.key_id)
        grafica._exigir(type(chave.public_key) is bytes and len(chave.public_key) == 32)
    todas = (*autoridades, *historico.raiz.keys, *(chave for _, chave in historico.identidades_emissoras))
    grafica._exigir(
        len({chave.key_id for chave in todas}) == len(todas)
        and len({chave.public_key for chave in todas}) == len(todas),
        "Chaves de recuperação e registro devem ser distintas entre si e das chaves gráficas.",
    )


def _validar_vinculo(doc, inspecao, sessao, chave):
    grafica._inteiro(doc["schema_version"], 1, 1)
    grafica._exigir(
        codec._identidade(doc) == inspecao.identidade
        and doc["root_config_sha256"] == inspecao.root_config_sha256
        and doc["key_id"] == chave.key_id and doc["purpose"] == FINALIDADE
        and grafica._base64(doc["challenge"], 32) == sessao.desafio
        and grafica._uuid(doc["operation_id"]) == inspecao.operation_id
        and doc["checkpoint_sha256"] == inspecao.checkpoint_sha256
        and _ler_fronteira(doc["candidate"]) == inspecao.candidato,
        "Vínculo da evidência divergente da sessão ou do checkpoint.",
    )


def _validade(doc, prova):
    emissao = grafica._instante(doc["issued_at_utc"])
    expira = grafica._instante(doc["expires_at_utc"])
    grafica._exigir(
        emissao <= prova.utc_minimo <= prova.utc_maximo < expira,
        "Evidência futura ou expirada no intervalo da prova UTC.",
    )
    return emissao, expira


_VINCULO = (
    "schema_version installation_id product_id environment_id root_config_sha256 key_id "
    "purpose challenge operation_id checkpoint_sha256 candidate issued_at_utc expires_at_utc"
)


def _validar_prova(prova, sessao, identidade):
    grafica._exigir(
        type(sessao) is SessaoRecuperacao and type(sessao.desafio) is bytes and len(sessao.desafio) == 32
        and type(prova) is codec.ProvaHorarioConfiavel and prova.identidade == identidade
        and prova.finalidade == FINALIDADE and type(prova.desafio) is bytes
        and prova.desafio == sessao.desafio
        and all(type(t) is datetime and t.tzinfo is timezone.utc
                for t in (prova.utc_minimo, prova.utc, prova.utc_maximo))
        and prova.utc_minimo <= prova.utc <= prova.utc_maximo
        and type(sessao.inicio_monotonico_ns) is int and type(prova.valido_ate_monotonico_ns) is int
        and 0 <= sessao.inicio_monotonico_ns <= monotonic_ns() < prova.valido_ate_monotonico_ns,
        "Prova UTC indisponível, divergente ou vencida.",
    )


def validar_evidencias_recuperacao(
    dados: bytes | None,
    provisionado: codec.ContextoLeituraCheckpoint,
    chaves: ChavesRecuperacaoProvisionadas,
    sessao: SessaoRecuperacao,
    prova: codec.ProvaHorarioConfiavel,
    autorizacao: DocumentoAssinado,
    reserva: DocumentoAssinado,
) -> EvidenciasRecuperacaoValidadas:
    """Reautentica o pending e comprova o vínculo das duas evidências externas."""
    inspecao, checkpoint = _inspecionar(dados, provisionado)
    grafica._exigir(
        inspecao.estado is codec.EstadoCheckpoint.PENDENTE,
        "A recuperação exige checkpoint pendente autenticado.",
    )
    candidato = checkpoint.pendente.candidate
    _validar_chaves(chaves, inspecao, candidato.historico)
    _validar_prova(prova, sessao, inspecao.identidade)

    doc = _documento(autorizacao, chaves.autoridade, DOMINIO_AUTORIZACAO)
    grafica._campos(doc, _VINCULO + " authorization_id")
    _validar_vinculo(doc, inspecao, sessao, chaves.autoridade)
    permissao = AutorizacaoRecuperacao(grafica._uuid(doc["authorization_id"]), *_validade(doc, prova))

    doc = _documento(reserva, chaves.registro_externo, DOMINIO_RESERVA)
    grafica._campos(
        doc, _VINCULO + " authorization_sha256 reservation_id revision status "
        "coverage_complete confirmed utc_floor",
    )
    _validar_vinculo(doc, inspecao, sessao, chaves.registro_externo)
    predecessor = None if doc["confirmed"] is None else _ler_fronteira(doc["confirmed"])
    grafica._exigir(
        doc["status"] == "reserved" and doc["coverage_complete"] is True
        and doc["authorization_sha256"] == sha256(autorizacao.documento).hexdigest()
        and predecessor == inspecao.confirmado,
        "Reserva sem cobertura, com outro predecessor ou sem vínculo com a autorização.",
    )
    marco = ReservaRecuperacao(
        grafica._uuid(doc["reservation_id"]), grafica._inteiro(doc["revision"]),
        grafica._instante(doc["utc_floor"]), *_validade(doc, prova),
    )
    grafica._exigir(
        permissao.issued_at_utc <= marco.issued_at_utc
        and marco.expires_at_utc <= permissao.expires_at_utc
        and candidato.last_confirmed_utc <= marco.utc_floor <= prova.utc_minimo,
        "Reserva fora da validade da autorização ou com piso UTC incoerente.",
    )
    registro = candidato.historico.registro
    for instante in (prova.utc_minimo, prova.utc_maximo):
        grafica._vigencia(
            registro.issued_at_utc, registro.expires_at_utc,
            grafica.HorarioConfiavel(instante, marco.utc_floor),
        )
    _validar_prova(prova, sessao, inspecao.identidade)
    return EvidenciasRecuperacaoValidadas(
        inspecao, permissao, marco, prova.valido_ate_monotonico_ns,
    )
