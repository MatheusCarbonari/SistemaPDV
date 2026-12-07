"""Importação ordinária do checkpoint gráfico sob a manutenção exclusiva T60."""

from __future__ import annotations

from base64 import b64encode
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
from secrets import token_bytes
from time import monotonic_ns
from typing import Callable
from uuid import uuid4

from services import checkpoint_confianca_grafica_service as codec
from services import confianca_grafica_service as grafica
from services import coordenador_atualizacao_service as coordenador
from services.contexto_instalacao_service import (
    ContextoInstalacao, ContextoInstalacaoError, validar_identidade_comercial_para_manutencao,
)
from services.evidencia_saude_service import _mover_sem_substituir_windows
from services.instancia_unica_service import (
    BackendMutex, InstanciaUnicaError, adquirir_manutencao_exclusiva,
)
from services.layout_publicavel_service import LayoutPublicavelError, _exigir_entrada_regular
from services.publicacao_aplicacao_service import (
    substituir_seletor_windows, sincronizar_volume_windows,
)
from services.temporarios_checkpoint_grafico_service import (
    limpar_temporarios_confirmados, nome_temporario_selado,
)

FINALIDADE_IMPORTACAO = "graphic-trust-import:v1"
NOME_DIRETORIO = "graphic-trust"
NOME_CHECKPOINT = "checkpoint.json"


class ImportacaoCheckpointError(RuntimeError):
    """A operação não produziu recibo de persistência."""


@dataclass(frozen=True, slots=True)
class ResultadoImportacaoCheckpoint:
    sequence: int
    record_sha256: str
    # Nulo para uma repetição idempotente, que não emite recibo.
    operation_id: str | None


def importar_checkpoint(
    contexto: ContextoInstalacao,
    registro: bytes,
    envelope: bytes,
    *,
    obter_contexto_provisionado: Callable[[], codec.ContextoLeituraCheckpoint],
    provedor_horario: codec.ProvedorHorarioConfiavel,
    backend_mutex: BackendMutex | None = None,
    verificar_administrador=None,
    verificar_acl_administrativa=None,
) -> ResultadoImportacaoCheckpoint:
    """Recebe documentos candidatos em memória e a fonte provisionada de um chamador confiável."""
    verificar_acl = (
        verificar_acl_administrativa or coordenador._verificar_acl_administrativa_windows
    )
    try:
        coordenador._exigir_administrador(
            verificar_administrador or coordenador._processo_windows_elevado
        )
        if not contexto.comercial:
            raise ImportacaoCheckpointError("A importação exige uma instalação comercial.")
        identidade = codec.IdentidadeCheckpoint(
            contexto.instalacao_id, contexto.produto_id, contexto.ambiente_id,
        )
        # A consulta externa pode demorar. A identidade e o piso serão conferidos sob o mutex.
        prova, exigir_prova_atual = _obter_prova(identidade, provedor_horario)
        with adquirir_manutencao_exclusiva(contexto, backend=backend_mutex) as exclusivo:
            if exclusivo.mutex_abandonado:
                raise ImportacaoCheckpointError("Mutex administrativo abandonado. Importação bloqueada.")
            return _importar_sob_exclusividade(
                contexto, registro, envelope, obter_contexto_provisionado,
                prova, exigir_prova_atual, verificar_acl,
            )
    except (
        ContextoInstalacaoError, coordenador.CoordenadorAtualizacaoError, InstanciaUnicaError,
        LayoutPublicavelError, grafica.ContratoConfiancaGraficaError, OSError, ValueError,
    ) as erro:
        raise ImportacaoCheckpointError(str(erro)) from erro


def _abrir_area_checkpoint(contexto, verificar_acl):
    caminhos = contexto.caminhos
    diretorio = caminhos.administrativo / NOME_DIRETORIO
    destino = diretorio / NOME_CHECKPOINT
    # Verifica todos os ancestrais antes de abrir a área protegida.
    for ancestral in (*reversed(diretorio.parents), diretorio):
        estado_diretorio = _exigir_entrada_regular(ancestral, diretorio=True)
    if not estado_diretorio.st_ino:
        raise ImportacaoCheckpointError("Diretório do checkpoint sem identidade física.")

    def comprovar_area():
        coordenador._acls_publicacao(
            contexto, verificar_acl, caminhos.raiz_ambiente,
            (caminhos.administrativo,), protegida=True,
        )
        coordenador._acls_publicacao(
            contexto, verificar_acl, caminhos.administrativo,
            (diretorio, caminhos.descritor_identidade),
        )
        observado = _exigir_entrada_regular(diretorio, diretorio=True)
        if not os.path.samestat(estado_diretorio, observado):
            raise ImportacaoCheckpointError("O diretório do checkpoint mudou.")

    def comprovar_arquivo(arquivo):
        comprovar_area()
        coordenador._acls_publicacao(contexto, verificar_acl, diretorio, (arquivo,))

    def ler(arquivo):
        comprovar_arquivo(arquivo)
        return _ler_arquivo(arquivo)

    comprovar_area()
    validar_identidade_comercial_para_manutencao(contexto)
    return destino, ler, comprovar_arquivo


def _importar_sob_exclusividade(
    contexto, registro, envelope, obter_contexto_provisionado, prova, exigir_prova_atual,
    verificar_acl,
):
    destino, ler, comprovar_arquivo = _abrir_area_checkpoint(contexto, verificar_acl)
    diretorio = destino.parent
    provisionado = obter_contexto_provisionado()
    identidade = codec.IdentidadeCheckpoint(
        contexto.instalacao_id, contexto.produto_id, contexto.ambiente_id,
    )
    if (type(provisionado) is not codec.ContextoLeituraCheckpoint
            or provisionado.identidade != identidade or prova.identidade != identidade):
        raise ImportacaoCheckpointError("Identidade do provisionamento divergente.")
    raiz = codec._raiz(provisionado)
    original = ler(destino)
    checkpoint = _autenticar(original[0], provisionado)
    if checkpoint.estado is codec.EstadoCheckpoint.PENDENTE:
        raise ImportacaoCheckpointError("Checkpoint pendente exige recuperação administrativa explícita.")

    anterior = checkpoint.confirmado
    exigir_prova_atual()
    piso = anterior.last_confirmed_utc if anterior else prova.utc
    horario = grafica.HorarioConfiavel(prova.utc, piso)
    validado = grafica.validar_registro_confianca_grafica(
        registro, envelope, raiz=raiz, horario=horario,
        anterior=anterior.historico if anterior else None,
    )
    # As duas extremidades comprovam emissão, expiração e retrocesso para o intervalo inteiro.
    for utc in (prova.utc_minimo, prova.utc_maximo):
        grafica._vigencia(
            validado.registro.issued_at_utc, validado.registro.expires_at_utc,
            grafica.HorarioConfiavel(utc, piso),
        )
    exigir_prova_atual()
    sequencia = validado.registro.sequence
    if anterior and sequencia == anterior.historico.registro.sequence:
        return ResultadoImportacaoCheckpoint(sequencia, validado.sha256, None)
    esperada = anterior.historico.registro.sequence + 1 if anterior else raiz.minimum_sequence
    if sequencia != esperada:
        raise ImportacaoCheckpointError("A importação ordinária exige a sequência consecutiva.")

    candidato = codec.SnapshotCheckpointV1(
        validado, registro, envelope, prova.utc, piso, max(prova.utc, piso),
    )
    operacao = str(uuid4())
    campos = {
        "schema_version": 1, **asdict(identidade),
        "root_config_sha256": checkpoint.root_config_sha256,
        "hmac_key_id": checkpoint.hmac_key_id,
    }
    # Codifica as duas fases antes da primeira gravação, inclusive para validar os limites do B1.
    pendente = codec.codificar_checkpoint({
        **campos, "state": "pending", "confirmed": _snapshot_documental(anterior) if anterior else None,
        "pending": {"operation_id": operacao, "candidate": _snapshot_documental(candidato)},
    }, provisionado)
    confirmado = codec.codificar_checkpoint({
        **campos, "state": "confirmed", "confirmed": _snapshot_documental(candidato), "pending": None,
    }, provisionado)

    # A imagem visível pode vir de uma promoção com resultado incerto. Esta barreira
    # comprova a base para a nova operação, sem emitir recibo pela operação anterior.
    sincronizar_volume_windows(diretorio)
    limpar_temporarios_confirmados(
        diretorio, provisionado, anterior, comprovar_arquivo, lambda: ler(destino) == original,
    )
    relido = _publicar(
        destino, original, pendente, provisionado, ler, exigir_prova_atual, "pending", operacao,
    )
    _publicar(
        destino, relido, confirmado, provisionado, ler, exigir_prova_atual, "confirmed", operacao,
    )
    try:
        exigir_prova_atual()
    except ImportacaoCheckpointError as erro:
        # A substituição já ocorreu e foi comprovada. A falha impede somente o recibo.
        raise ImportacaoCheckpointError(f"Checkpoint confirmado publicado sem recibo. {erro}") from erro
    return ResultadoImportacaoCheckpoint(sequencia, validado.sha256, operacao)


def _obter_prova(identidade, provedor, *, finalidade=FINALIDADE_IMPORTACAO):
    desafio = token_bytes(32)
    ultimo = monotonic_ns()
    prova = provedor.obter_prova(identidade, finalidade=finalidade, desafio=desafio)
    if (type(prova) is not codec.ProvaHorarioConfiavel
            or prova.identidade != identidade or prova.finalidade != finalidade
            or type(prova.desafio) is not bytes or prova.desafio != desafio):
        raise ImportacaoCheckpointError("Prova UTC indisponível ou desvinculada da operação.")
    if (
        any(type(utc) is not datetime or utc.tzinfo is not timezone.utc
            for utc in (prova.utc_minimo, prova.utc, prova.utc_maximo))
        or not prova.utc_minimo <= prova.utc <= prova.utc_maximo
        or type(prova.valido_ate_monotonico_ns) is not int
    ):
        raise ImportacaoCheckpointError("Intervalo UTC ou prazo monotônico incompatível.")

    def exigir_prova_atual():
        nonlocal ultimo
        agora = monotonic_ns()
        if not ultimo <= agora < prova.valido_ate_monotonico_ns:
            raise ImportacaoCheckpointError("Prova UTC expirada ou relógio monotônico inconsistente.")
        ultimo = agora

    exigir_prova_atual()
    return prova, exigir_prova_atual


def _snapshot_documental(snapshot):
    historico = snapshot.historico
    return {
        "sequence": historico.registro.sequence,
        "record_sha256": historico.sha256,
        "record_b64": b64encode(snapshot.registro_bytes).decode("ascii"),
        "root_signatures_b64": b64encode(snapshot.envelope_bytes).decode("ascii"),
        "issuer_identities": [
            {"issuer_id": emissor, "key_id": chave.key_id,
             "public_key": b64encode(chave.public_key).decode("ascii")}
            for emissor, chave in historico.identidades_emissoras
        ],
        "validated_at_utc": snapshot.validated_at_utc.isoformat(),
        "validation_floor_utc": snapshot.validation_floor_utc.isoformat(),
        "last_confirmed_utc": snapshot.last_confirmed_utc.isoformat(),
    }


def _autenticar(dados, provisionado):
    inspecao = codec.inspecionar_checkpoint(dados, provisionado)
    if inspecao.checkpoint is None:
        raise ImportacaoCheckpointError(f"Checkpoint incompatível. {inspecao.motivo}")
    return inspecao.checkpoint


def _assinatura_fisica(estado):
    return estado.st_dev, estado.st_ino, estado.st_nlink, estado.st_size, estado.st_mtime_ns


def _ler_arquivo(caminho: Path):
    anterior = _exigir_entrada_regular(caminho, diretorio=False)
    assinatura = _assinatura_fisica(anterior)
    if not anterior.st_ino or not 0 < anterior.st_size <= codec.MAX_CHECKPOINT:
        raise ImportacaoCheckpointError("Arquivo do checkpoint fora do limite ou sem identidade física.")
    with caminho.open("rb") as arquivo:
        if _assinatura_fisica(os.fstat(arquivo.fileno())) != assinatura:
            raise ImportacaoCheckpointError("O checkpoint mudou durante a abertura.")
        dados = arquivo.read(codec.MAX_CHECKPOINT + 1)
        if len(dados) != anterior.st_size or _assinatura_fisica(os.fstat(arquivo.fileno())) != assinatura:
            raise ImportacaoCheckpointError("O checkpoint mudou durante a leitura.")
    if _assinatura_fisica(_exigir_entrada_regular(caminho, diretorio=False)) != assinatura:
        raise ImportacaoCheckpointError("O checkpoint mudou após a leitura.")
    return dados, assinatura


def _gravar_temporario(caminho, dados):
    with caminho.open("xb") as arquivo:
        arquivo.write(dados)
        arquivo.flush()
        os.fsync(arquivo.fileno())
        return _assinatura_fisica(os.fstat(arquivo.fileno()))


def _publicar(destino, anterior, dados, provisionado, ler, exigir_prova_atual, fase, operacao):
    temporario = destino.with_name(f".{destino.name}.{uuid4().hex}.tmp")
    etapa = "escrita do temporário"
    try:
        criado = _gravar_temporario(temporario, dados)
        etapa = "releitura do temporário"
        observados, fisico = ler(temporario)
        if observados != dados or fisico != criado:
            raise ImportacaoCheckpointError("O conteúdo ou a identidade do temporário diverge.")
        _autenticar(observados, provisionado)
        etapa = "selagem do temporário"
        selado = destino.with_name(nome_temporario_selado(provisionado, operacao, fase, fisico, dados))
        _mover_sem_substituir_windows(temporario, selado)
        if _assinatura_fisica(_exigir_entrada_regular(selado, diretorio=False)) != fisico:
            raise ImportacaoCheckpointError("A identidade do temporário selado diverge.")
        if ler(destino) != anterior:
            raise ImportacaoCheckpointError("O predecessor mudou antes da substituição.")
        exigir_prova_atual()
        etapa = "substituição"
        substituir_seletor_windows(selado, destino)
        etapa = "sincronização do volume"
        sincronizar_volume_windows(destino.parent)
        etapa = "releitura do destino"
        relido = ler(destino)
        if relido != (dados, fisico):
            raise ImportacaoCheckpointError("O checkpoint publicado diverge do temporário.")
        _autenticar(relido[0], provisionado)
        return relido
    except (OSError, LayoutPublicavelError, coordenador.CoordenadorAtualizacaoError,
            ImportacaoCheckpointError) as erro:
        raise ImportacaoCheckpointError(f"{fase}, {etapa}. {erro}") from erro
