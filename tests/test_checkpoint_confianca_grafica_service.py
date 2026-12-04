from copy import deepcopy
from dataclasses import asdict, replace
from datetime import timedelta
import hashlib
import hmac
import json
from secrets import token_bytes
from types import SimpleNamespace
from uuid import uuid4

import pytest

from services import checkpoint_confianca_grafica_service as checkpoint
from services import confianca_grafica_service as grafica
from tests.test_confianca_grafica_service import assinar_registro, base64_canonica, canonico, vetor


def selar(payload, contexto):
    mensagem = b"Sistema-PDV:graphic-trust-checkpoint:v1\x00" + canonico(payload)
    selo = hmac.new(contexto.segredo, mensagem, hashlib.sha256).hexdigest()
    return canonico({"payload": payload, "hmac_sha256": selo})


def snapshot(vetor, **alteracoes):
    registro = {**vetor.registro, **alteracoes}
    dados = canonico(registro)
    envelope = canonico(assinar_registro(vetor, dados))
    utc = vetor.hora.utc.isoformat()
    return {
        "sequence": registro["sequence"], "record_sha256": hashlib.sha256(dados).hexdigest(),
        "record_b64": base64_canonica(dados), "root_signatures_b64": base64_canonica(envelope),
        "issuer_identities": [
            {campo: emissor[campo] for campo in ("issuer_id", "key_id", "public_key")}
            for emissor in registro["issuers"]
        ],
        "validated_at_utc": utc, "validation_floor_utc": utc, "last_confirmed_utc": utc,
    }


@pytest.fixture
def documentos(vetor):
    identidade = checkpoint.IdentidadeCheckpoint(
        str(uuid4()), vetor.raiz.product_id, vetor.raiz.environment_id,
    )
    raiz = {
        **asdict(identidade), "schema_version": 1, "root_id": vetor.raiz.root_id,
        "root_generation": 1, "minimum_sequence": 5, "hmac_key_id": "chave-local",
        "keys": [
            {"key_id": chave.key_id, "public_key": base64_canonica(chave.public_key)}
            for chave in vetor.raiz.keys
        ],
        "authorized_profiles": [asdict(grafica.PERFIL_INICIAL)],
    }
    contexto = checkpoint.ContextoLeituraCheckpoint(
        identidade, canonico(raiz), "chave-local", token_bytes(32),
    )
    inicial = {
        **asdict(identidade), "schema_version": 1, "state": "initial",
        "root_config_sha256": hashlib.sha256(contexto.configuracao_raiz).hexdigest(),
        "hmac_key_id": "chave-local", "confirmed": None, "pending": None,
    }
    confirmado = {
        **inicial, "state": "confirmed",
        "confirmed": snapshot(vetor, revoked_key_ids=["revogada"]),
    }
    pendente = {
        **confirmado, "state": "pending",
        "pending": {"operation_id": str(uuid4()), "candidate": snapshot(
            vetor, sequence=6, revoked_key_ids=["outra", "revogada"],
        )},
    }
    return SimpleNamespace(
        raiz=raiz, contexto=contexto, inicial=inicial, confirmado=confirmado, pendente=pendente,
    )


def inspecionar(documentos, payload):
    return checkpoint.inspecionar_checkpoint(selar(payload, documentos.contexto), documentos.contexto)


@pytest.mark.parametrize("estado", ["inicial", "confirmado", "pendente"])
def test_round_trip_com_vetor_efemero(documentos, estado):
    payload = getattr(documentos, estado)
    dados = checkpoint.codificar_checkpoint(payload, documentos.contexto)
    assert dados == selar(payload, documentos.contexto)
    resultado = checkpoint.inspecionar_checkpoint(dados, documentos.contexto)
    assert resultado.estado is checkpoint.EstadoCheckpoint[estado.upper()]
    assert resultado.checkpoint.identidade == documentos.contexto.identidade


@pytest.mark.parametrize("campo", [
    "schema_version", "state", "installation_id", "product_id", "environment_id",
    "root_config_sha256", "hmac_key_id", "confirmed", "pending",
])
def test_todos_os_campos_do_payload_estao_autenticados(documentos, campo):
    dados = selar(documentos.pendente, documentos.contexto)
    envelope = json.loads(dados)
    envelope["payload"][campo] = "adulterado"
    resultado = checkpoint.inspecionar_checkpoint(canonico(envelope), documentos.contexto)
    assert resultado.estado is checkpoint.EstadoCheckpoint.INCOMPATIVEL
    assert resultado.motivo == "HMAC inválido."


def test_hmac_cobre_campos_aninhados(documentos):
    dados = selar(documentos.pendente, documentos.contexto)
    caminhos = [("pending", "operation_id")]
    campos = tuple(documentos.confirmado["confirmed"])
    caminhos.extend(("confirmed", campo) for campo in campos)
    caminhos.extend(("pending", "candidate", campo) for campo in campos)
    for caminho in caminhos:
        envelope = json.loads(dados)
        objeto = envelope["payload"]
        for campo in caminho[:-1]:
            objeto = objeto[campo]
        objeto[caminho[-1]] = "adulterado"
        resultado = checkpoint.inspecionar_checkpoint(canonico(envelope), documentos.contexto)
        assert resultado.motivo == "HMAC inválido.", caminho


@pytest.mark.parametrize(("campo", "valor"), [
    ("schema_version", 2), ("schema_version", True), ("state", "incompatible"),
    ("state", []), ("installation_id", "não-uuid"), ("product_id", str(uuid4())),
    ("environment_id", str(uuid4())), ("root_config_sha256", "0" * 64),
    ("hmac_key_id", "outra"), ("confirmed", {}), ("pending", {}),
])
def test_payload_reautenticado_mas_incompativel(documentos, campo, valor):
    resultado = inspecionar(documentos, {**documentos.inicial, campo: valor})
    assert resultado.estado is checkpoint.EstadoCheckpoint.INCOMPATIVEL
    assert resultado.checkpoint is None


def test_recusa_hmac_incorreto_segredo_raiz_e_copia(documentos):
    contexto = documentos.contexto
    dados = selar(documentos.inicial, contexto)
    hmac_invalido = canonico({"payload": documentos.inicial, "hmac_sha256": "0" * 64})
    assert checkpoint.inspecionar_checkpoint(hmac_invalido, contexto).motivo == "HMAC inválido."
    estrangeira = replace(contexto.identidade, installation_id=str(uuid4()))
    for outro in (
        replace(contexto, segredo=token_bytes(32)),
        replace(contexto, segredo=b""),
        replace(contexto, hmac_key_id="outra"),
        replace(contexto, configuracao_raiz=canonico({**documentos.raiz, "minimum_sequence": 6})),
        replace(contexto, configuracao_raiz=canonico({**documentos.raiz, "keys": []})),
        replace(contexto, identidade=estrangeira, configuracao_raiz=canonico(
            {**documentos.raiz, **asdict(estrangeira)},
        )),
    ):
        assert checkpoint.inspecionar_checkpoint(dados, outro).estado is checkpoint.EstadoCheckpoint.INCOMPATIVEL


@pytest.mark.parametrize("dados", [
    None, b"\xff", b'{"a":1,"a":1}\n', b'[[[[[[[[[0]]]]]]]]]\n',
    b" " * (checkpoint.MAX_CHECKPOINT + 1), b"{}",
])
def test_recusa_codec_invalido(documentos, dados):
    assert checkpoint.inspecionar_checkpoint(dados, documentos.contexto).estado is checkpoint.EstadoCheckpoint.INCOMPATIVEL


@pytest.mark.parametrize(("campo", "valor"), [
    ("sequence", 6), ("sequence", True), ("record_sha256", "0" * 64),
    ("record_b64", "Zg"), ("root_signatures_b64", "Zg=="),
    ("issuer_identities", []), ("validated_at_utc", "2026-11-30T12:00:00Z"),
    ("validation_floor_utc", "2026-12-01T12:00:00+00:00"),
    ("last_confirmed_utc", "2026-11-29T12:00:00+00:00"),
])
def test_snapshot_reautenticado_mas_incoerente(documentos, campo, valor):
    payload = deepcopy(documentos.confirmado)
    payload["confirmed"][campo] = valor
    assert inspecionar(documentos, payload).estado is checkpoint.EstadoCheckpoint.INCOMPATIVEL


@pytest.mark.parametrize("caso", ["id", "material", "emissor", "raiz", "limite"])
def test_recusa_historico_contraditorio(documentos, caso):
    payload = deepcopy(documentos.confirmado)
    historico = payload["confirmed"]["issuer_identities"]
    identidade = historico[0]
    if caso == "id":
        historico.append({**identidade, "public_key": base64_canonica(token_bytes(32))})
    elif caso == "material":
        historico.append({**identidade, "key_id": "outra"})
    elif caso == "emissor":
        identidade["issuer_id"] = "outro"
    elif caso == "raiz":
        historico.append({**identidade, **documentos.raiz["keys"][0]})
    else:
        historico *= checkpoint.MAX_IDENTIDADES + 1
    assert inspecionar(documentos, payload).estado is checkpoint.EstadoCheckpoint.INCOMPATIVEL


@pytest.mark.parametrize("caso", ["salto", "revogacao", "historico", "piso"])
def test_pendente_preserva_sucessao_documental(documentos, vetor, caso):
    payload = deepcopy(documentos.pendente)
    pendente = payload["pending"]
    if caso == "salto":
        pendente["candidate"] = snapshot(vetor, sequence=7, revoked_key_ids=["revogada"])
    elif caso == "revogacao":
        pendente["candidate"] = snapshot(vetor, sequence=6)
    elif caso == "historico":
        payload["confirmed"]["issuer_identities"].append({
            "issuer_id": "retirado", "key_id": "retirada",
            "public_key": base64_canonica(token_bytes(32)),
        })
    else:
        pendente["candidate"]["validation_floor_utc"] = (
            vetor.hora.utc - timedelta(seconds=1)
        ).isoformat()
    assert inspecionar(documentos, payload).estado is checkpoint.EstadoCheckpoint.INCOMPATIVEL


def test_pendente_pode_preservar_estado_inicial(documentos, vetor):
    payload = {
        **documentos.inicial, "state": "pending",
        "pending": {"operation_id": str(uuid4()), "candidate": snapshot(vetor)},
    }
    resultado = inspecionar(documentos, payload)
    assert resultado.estado is checkpoint.EstadoCheckpoint.PENDENTE
    assert resultado.checkpoint.confirmado is None


def test_pendente_preserva_emissor_retirado(documentos, vetor):
    payload = deepcopy(documentos.pendente)
    candidato = snapshot(vetor, sequence=6, issuers=[], revoked_key_ids=["revogada"])
    candidato["issuer_identities"] = payload["confirmed"]["issuer_identities"]
    payload["pending"]["candidate"] = candidato
    resultado = inspecionar(documentos, payload)
    assert resultado.estado is checkpoint.EstadoCheckpoint.PENDENTE
    historico = resultado.checkpoint.pendente.candidate.historico
    assert historico.registro.issuers == ()
    assert len(historico.identidades_emissoras) == 1


def test_reconstroi_historico_expirado_sem_autorizar_uso_corrente(documentos, vetor):
    resultado = inspecionar(documentos, documentos.confirmado)
    assert resultado.estado is checkpoint.EstadoCheckpoint.CONFIRMADO
    snap = resultado.checkpoint.confirmado
    expirado = vetor.hora.utc + timedelta(days=15)
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="expirado"):
        grafica.validar_registro_confianca_grafica(
            snap.registro_bytes, snap.envelope_bytes, raiz=vetor.raiz,
            horario=grafica.HorarioConfiavel(expirado, expirado), anterior=None,
        )
    assert not hasattr(resultado, "recibo")
    assert not hasattr(resultado, "autorizacao_comercial")
