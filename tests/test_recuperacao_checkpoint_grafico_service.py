from dataclasses import asdict, replace
from datetime import timedelta
from hashlib import sha256
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from services import checkpoint_confianca_grafica_service as codec
from services import confianca_grafica_service as grafica
from services import recuperacao_checkpoint_grafico_service as b3
from tests.test_checkpoint_confianca_grafica_service import documentos as fixture_documentos
from tests.test_checkpoint_confianca_grafica_service import selar, snapshot
from tests.test_confianca_grafica_service import base64_canonica, canonico
from tests.test_confianca_grafica_service import vetor as fixture_vetor

# Expõe as fixtures importadas com os nomes esperados pelo pytest.
documentos = fixture_documentos
vetor = fixture_vetor


def fronteira(valor):
    return {**asdict(valor), "utc_floor": valor.utc_floor.isoformat()} if valor else None


@pytest.fixture
def evidencias(documentos, vetor, monkeypatch):
    origem = selar(documentos.pendente, documentos.contexto)
    i = b3.inspecionar_recuperacao(origem, documentos.contexto)
    privada, registro = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    chaves = b3.ChavesRecuperacaoProvisionadas(
        i.identidade, i.root_config_sha256,
        grafica.ChavePublicaGrafica("recuperacao", privada.public_key().public_bytes_raw()),
        grafica.ChavePublicaGrafica("externo", registro.public_key().public_bytes_raw()),
    )
    monkeypatch.setattr(b3, "monotonic_ns", lambda: 100)
    sessao = b3.iniciar_sessao_recuperacao()
    utc = vetor.hora.utc
    prova = codec.ProvaHorarioConfiavel(i.identidade, b3.FINALIDADE, sessao.desafio, utc, utc, utc, 110)
    comum = {
        "schema_version": 1, **asdict(i.identidade), "root_config_sha256": i.root_config_sha256,
        "purpose": b3.FINALIDADE, "challenge": base64_canonica(sessao.desafio),
        "operation_id": i.operation_id, "checkpoint_sha256": i.checkpoint_sha256,
        "candidate": fronteira(i.candidato),
        "issued_at_utc": (utc - timedelta(minutes=1)).isoformat(),
        "expires_at_utc": (utc + timedelta(minutes=1)).isoformat(),
    }
    autorizacao = {**comum, "key_id": "recuperacao", "authorization_id": str(uuid4())}
    reserva = {
        **comum, "key_id": "externo", "authorization_sha256": sha256(canonico(autorizacao)).hexdigest(),
        "reservation_id": str(uuid4()), "revision": 3, "status": "reserved",
        "coverage_complete": True, "confirmed": fronteira(i.confirmado), "utc_floor": utc.isoformat(),
    }

    def assinar(doc, chave, dominio):
        bytes_doc = doc if isinstance(doc, bytes) else canonico(doc)
        return b3.DocumentoAssinado(bytes_doc, chave.sign(dominio + bytes_doc))

    def validar(*, auth=None, ref=None, atual=origem, ancora=chaves, prova_utc=prova,
                sessao_utc=sessao, dominio=b3.DOMINIO_AUTORIZACAO, chave=privada, chave_ref=registro):
        return b3.validar_evidencias_recuperacao(
            atual, documentos.contexto, ancora, sessao_utc, prova_utc,
            assinar(autorizacao if auth is None else auth, chave, dominio),
            assinar(reserva if ref is None else ref, chave_ref, b3.DOMINIO_RESERVA),
        )

    return validar, autorizacao, reserva, chaves, prova, sessao


def test_inspecao_e_validacao_sao_documentais(evidencias):
    validar, _, _, _, _, _ = evidencias
    resultado = validar()
    assert resultado.inspecao.candidato.sequence == 6
    assert resultado.inspecao.confirmado.sequence == 5
    assert resultado.reserva.revision == 3
    assert not hasattr(resultado, "recibo")


@pytest.mark.parametrize("estado", ["inicial", "confirmado", "ausente", "adulterado"])
def test_inspeciona_sem_promover_e_recusa_outros_estados(documentos, evidencias, estado):
    validar, *_ = evidencias
    if estado == "ausente":
        dados = None
    elif estado == "adulterado":
        dados = selar(documentos.pendente, replace(documentos.contexto, segredo=b"x" * 32))
    else:
        dados = selar(getattr(documentos, estado), documentos.contexto)
    i = b3.inspecionar_recuperacao(dados, documentos.contexto)
    assert i.estado is not codec.EstadoCheckpoint.PENDENTE
    assert i.operation_id is None
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="pendente autenticado"):
        validar(atual=dados)


@pytest.mark.parametrize(("campo", "valor"), [
    ("operation_id", str(uuid4())), ("installation_id", str(uuid4())),
    ("product_id", str(uuid4())), ("environment_id", str(uuid4())),
    ("root_config_sha256", "a" * 64), ("checkpoint_sha256", "b" * 64),
    ("purpose", "importacao"), ("challenge", base64_canonica(b"x" * 32)),
    ("schema_version", True), ("key_id", "outra"),
    ("issued_at_utc", "9999-01-01T00:00:00+00:00"),
    ("expires_at_utc", "2000-01-01T00:00:00+00:00"),
])
def test_recusa_autorizacao_assinada_fora_do_escopo(evidencias, campo, valor):
    validar, autorizacao, *_ = evidencias
    with pytest.raises(grafica.ContratoConfiancaGraficaError):
        validar(auth={**autorizacao, campo: valor})


@pytest.mark.parametrize(("campo", "valor"), [
    ("status", "consumed"), ("status", "revoked"), ("status", "uncertain"),
    ("coverage_complete", False), ("coverage_complete", 1),
    ("revision", 0), ("authorization_sha256", "a" * 64),
    ("confirmed", None), ("utc_floor", "2000-01-01T00:00:00+00:00"),
    ("utc_floor", "9999-01-01T00:00:00+00:00"),
])
def test_recusa_reserva_sem_prova_da_fronteira_externa(evidencias, campo, valor):
    validar, _, reserva, *_ = evidencias
    with pytest.raises(grafica.ContratoConfiancaGraficaError):
        validar(ref={**reserva, campo: valor})


@pytest.mark.parametrize(("campo", "valor"), [
    ("sequence", 7), ("record_sha256", "a" * 64), ("history_sha256", "b" * 64),
    ("utc_floor", "2025-01-01T00:00:00+00:00"),
])
def test_recusa_referencia_para_outro_candidato(evidencias, campo, valor):
    validar, _, reserva, *_ = evidencias
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="Vínculo"):
        validar(ref={**reserva, "candidate": {**reserva["candidate"], campo: valor}})


def test_recusa_checkpoint_antigo_com_hmac_valido(documentos, vetor, evidencias):
    validar, *_ = evidencias
    alternativo = {
        **documentos.pendente,
        "confirmed": snapshot(vetor),
        "pending": {**documentos.pendente["pending"], "candidate": snapshot(vetor, sequence=6)},
    }
    antigo = selar(alternativo, documentos.contexto)
    assert b3.inspecionar_recuperacao(antigo, documentos.contexto).estado is codec.EstadoCheckpoint.PENDENTE
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="Vínculo"):
        validar(atual=antigo)


def test_recusa_assinatura_dominio_e_provisionamento_incorretos(evidencias):
    validar, _, _, chaves, *_ = evidencias
    for argumentos in (
        {"dominio": b3.DOMINIO_RESERVA},
        {"chave": Ed25519PrivateKey.generate()},
        {"chave_ref": Ed25519PrivateKey.generate()},
        {"ancora": replace(chaves, registro_externo=chaves.autoridade)},
        {"ancora": replace(chaves, root_config_sha256="c" * 64)},
    ):
        with pytest.raises(grafica.ContratoConfiancaGraficaError):
            validar(**argumentos)


def test_recusa_prova_vencida_e_evidencia_de_outra_sessao(evidencias):
    validar, _, _, _, prova, sessao = evidencias
    for argumentos in (
        {"prova_utc": None},
        {"prova_utc": replace(prova, valido_ate_monotonico_ns=100)},
        {"prova_utc": replace(prova, utc_maximo=prova.utc + timedelta(minutes=1))},
        {"sessao_utc": replace(sessao, inicio_monotonico_ns=101)},
        {"prova_utc": replace(prova, desafio=b"x" * 32), "sessao_utc": replace(sessao, desafio=b"x" * 32)},
    ):
        with pytest.raises(grafica.ContratoConfiancaGraficaError):
            validar(**argumentos)


def test_primeira_pendencia_exige_predecessor_externo_explicitamente_nulo(documentos, evidencias):
    validar, auth, ref, *_ = evidencias
    pendente = {**documentos.inicial, "state": "pending", "pending": {
        **documentos.pendente["pending"], "candidate": documentos.confirmado["confirmed"],
    }}
    dados = selar(pendente, documentos.contexto)
    i = b3.inspecionar_recuperacao(dados, documentos.contexto)
    assert i.candidato.sequence == documentos.raiz["minimum_sequence"]
    campos = {"checkpoint_sha256": i.checkpoint_sha256, "candidate": fronteira(i.candidato)}
    auth = {**auth, **campos}
    ref = {**ref, **campos, "authorization_sha256": sha256(canonico(auth)).hexdigest()}
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="predecessor"):
        validar(atual=dados, auth=auth, ref=ref)
    assert validar(atual=dados, auth=auth, ref={**ref, "confirmed": None}).inspecao.confirmado is None


def test_recusa_candidato_expirado_com_evidencias_externas_vigentes(evidencias):
    validar, auth, ref, _, prova, _ = evidencias
    atual = prova.utc + timedelta(days=15)
    janela = {"issued_at_utc": atual.isoformat(),
              "expires_at_utc": (atual + timedelta(minutes=1)).isoformat()}
    auth = {**auth, **janela}
    ref = {**ref, **janela, "authorization_sha256": sha256(canonico(auth)).hexdigest()}
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="expirado"):
        validar(auth=auth, ref=ref, prova_utc=replace(prova, utc=atual, utc_minimo=atual, utc_maximo=atual))


def test_recusa_reserva_assinada_de_outra_sessao(evidencias):
    validar, _, reserva, _, _, sessao = evidencias
    outra = b3.iniciar_sessao_recuperacao()
    assert outra.desafio != sessao.desafio
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="Vínculo"):
        validar(ref={**reserva, "challenge": base64_canonica(outra.desafio)})


@pytest.mark.parametrize("tipo", ["auth", "ref"])
@pytest.mark.parametrize(("dados", "motivo"), [
    (b"\xff", "JSON canônico inválido"),
    (b'{"schema_version":', "JSON canônico inválido"),
    (b'{"schema_version":1,"schema_version":1}\n', "JSON canônico inválido"),
    (b'{"schema_version":1}', "JSON fora da representação canônica"),
])
def test_recusa_documento_assinado_malformado(evidencias, tipo, dados, motivo):
    validar, *_ = evidencias
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match=motivo):
        validar(**{tipo: dados})


@pytest.mark.parametrize("tipo", ["auth", "ref"])
def test_recusa_evidencia_assinada_um_byte_acima_de_8_kib(evidencias, tipo):
    validar, autorizacao, reserva, *_ = evidencias
    documento = {**(autorizacao if tipo == "auth" else reserva), "padding": ""}
    documento["padding"] = "x" * (8193 - len(canonico(documento)))
    dados = canonico(documento)
    assert len(dados) == 8193
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="Tamanho inválido"):
        validar(**{tipo: dados})
