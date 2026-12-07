"""Recuperação local explícita de uma pendência autenticada no host T60."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import Callable
from uuid import uuid4

from services import checkpoint_confianca_grafica_service as codec
from services import confianca_grafica_service as grafica
from services import coordenador_atualizacao_service as coordenador
from services import importacao_checkpoint_grafico_service as b2
from services.contexto_instalacao_service import ContextoInstalacao
from services.diagnostico_publicado_service import _validar_host_supervisor
from services.instancia_unica_service import adquirir_manutencao_exclusiva
from services.recuperacao_checkpoint_grafico_service import InspecaoRecuperacao, _inspecionar

FINALIDADE_RECUPERACAO_LOCAL = "graphic-trust-local-recovery:v1"


@dataclass(frozen=True, slots=True)
class ObservacaoCheckpointLocal:
    """Pré-condição de concorrência. A autorização vem do host e do token Windows."""

    documento: InspecaoRecuperacao
    identidade_fisica: tuple[int, int, int, int, int]


@dataclass(frozen=True, slots=True)
class ReciboRecuperacaoLocal:
    operacao_recuperacao: str
    operacao_pendente: str
    sequence: int
    record_sha256: str


def _exigir_host(contexto):
    coordenador._exigir_administrador(coordenador._processo_windows_elevado)
    _validar_host_supervisor(contexto)


def _ler_sob_mutex(contexto, obter_contexto_provisionado):
    destino, ler, _ = b2._abrir_area_checkpoint(
        contexto, coordenador._verificar_acl_administrativa_windows,
    )
    provisionado = obter_contexto_provisionado()
    identidade = codec.IdentidadeCheckpoint(
        contexto.instalacao_id, contexto.produto_id, contexto.ambiente_id,
    )
    if (type(provisionado) is not codec.ContextoLeituraCheckpoint
            or provisionado.identidade != identidade):
        raise b2.ImportacaoCheckpointError("Identidade do provisionamento divergente.")
    original = ler(destino)
    documento, checkpoint = _inspecionar(original[0], provisionado)
    return destino, ler, provisionado, original, checkpoint, ObservacaoCheckpointLocal(documento, original[1])


def _exigir_mutex(exclusivo):
    if exclusivo.mutex_abandonado:
        raise b2.ImportacaoCheckpointError("Mutex administrativo abandonado. Recuperação bloqueada.")


def inspecionar_checkpoint_local(
    contexto: ContextoInstalacao,
    *,
    obter_contexto_provisionado: Callable[[], codec.ContextoLeituraCheckpoint],
) -> ObservacaoCheckpointLocal:
    """Lê o checkpoint protegido sem autorizar gravações ou emitir recibo."""
    _exigir_host(contexto)
    with adquirir_manutencao_exclusiva(contexto) as exclusivo:
        _exigir_mutex(exclusivo)
        return _ler_sob_mutex(contexto, obter_contexto_provisionado)[-1]


def recuperar_checkpoint_local(
    contexto: ContextoInstalacao,
    observacao: ObservacaoCheckpointLocal,
    *,
    obter_contexto_provisionado: Callable[[], codec.ContextoLeituraCheckpoint],
    provedor_horario: codec.ProvedorHorarioConfiavel | None,
) -> ReciboRecuperacaoLocal:
    """Confirma somente a pendência observada. Uso interno por um host confiável."""
    _exigir_host(contexto)
    if (type(observacao) is not ObservacaoCheckpointLocal
            or observacao.documento.estado is not codec.EstadoCheckpoint.PENDENTE):
        raise b2.ImportacaoCheckpointError("A recuperação exige observação de um checkpoint pendente.")
    if provedor_horario is None:
        raise b2.ImportacaoCheckpointError("Prova UTC confiável indisponível.")

    identidade = codec.IdentidadeCheckpoint(
        contexto.instalacao_id, contexto.produto_id, contexto.ambiente_id,
    )
    prova, exigir_prova_atual = b2._obter_prova(
        identidade, provedor_horario, finalidade=FINALIDADE_RECUPERACAO_LOCAL,
    )
    with adquirir_manutencao_exclusiva(contexto) as exclusivo:
        _exigir_mutex(exclusivo)
        destino, ler, provisionado, original, checkpoint, atual = _ler_sob_mutex(
            contexto, obter_contexto_provisionado,
        )
        if atual.documento.estado is not codec.EstadoCheckpoint.PENDENTE:
            raise b2.ImportacaoCheckpointError(
                "O checkpoint corrente não está pendente. Nenhum recibo foi emitido.",
            )
        if atual != observacao:
            raise b2.ImportacaoCheckpointError("O checkpoint mudou desde a inspeção.")
        exigir_prova_atual()
        pendente = checkpoint.pendente
        candidato = pendente.candidate
        registro = candidato.historico.registro
        piso = candidato.last_confirmed_utc
        for utc in (prova.utc_minimo, prova.utc_maximo):
            grafica._vigencia(
                registro.issued_at_utc, registro.expires_at_utc,
                grafica.HorarioConfiavel(utc, piso),
            )

        confirmado = codec.codificar_checkpoint({
            "schema_version": 1, **asdict(identidade),
            "root_config_sha256": checkpoint.root_config_sha256,
            "hmac_key_id": checkpoint.hmac_key_id,
            "state": "confirmed", "pending": None,
            "confirmed": b2._snapshot_documental(replace(candidato, last_confirmed_utc=max(piso, prova.utc))),
        }, provisionado)

        # O pending observado é a primeira fase. Comprova sua persistência antes de confirmar.
        b2.sincronizar_volume_windows(destino.parent)
        if ler(destino) != original:
            raise b2.ImportacaoCheckpointError("O pendente mudou após a barreira de volume.")
        exigir_prova_atual()
        operacao = str(uuid4())
        b2._publicar(destino, original, confirmado, provisionado, ler, exigir_prova_atual, "confirmed", operacao)
        try:
            exigir_prova_atual()
        except b2.ImportacaoCheckpointError as erro:
            raise b2.ImportacaoCheckpointError(f"Checkpoint confirmado publicado sem recibo. {erro}") from erro
        return ReciboRecuperacaoLocal(
            operacao, pendente.operation_id, registro.sequence, candidato.historico.sha256,
        )
