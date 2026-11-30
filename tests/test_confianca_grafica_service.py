import base64
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
from types import SimpleNamespace
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from services import confianca_grafica_service as grafica
from services.manifesto_pacote_service import serializar_json_canonico


def canonico(documento):
    return serializar_json_canonico(documento) + b"\n"


def base64_canonica(dados):
    return base64.b64encode(dados).decode("ascii")


def assinatura(key_id, chave, dominio, dados):
    return {"key_id": key_id, "algorithm": "Ed25519",
            "signature": base64_canonica(chave.sign(dominio + dados))}


@pytest.fixture
def vetor():
    agora = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
    perfil = {"profile_id": "windows11-pro-25h2-x64", "profile_version": 1}
    produto, ambiente = str(uuid4()), str(uuid4())
    privadas = {f"raiz-{i}": Ed25519PrivateKey.generate() for i in range(3)}
    emissora = Ed25519PrivateKey.generate()
    raiz = grafica.RaizGraficaConfiavel(
        "raiz-grafica", 1, produto, ambiente,
        tuple(grafica.ChavePublicaGrafica(k, v.public_key().public_bytes_raw())
              for k, v in privadas.items()),
        5, (grafica.PERFIL_INICIAL,),
    )
    registro = {
        "contract_version": 1, "root_id": "raiz-grafica", "root_generation": 1,
        "product_id": produto, "environment_id": ambiente, "sequence": 5,
        "issued_at_utc": agora.isoformat(),
        "expires_at_utc": (agora + timedelta(days=14)).isoformat(),
        "issuers": [{
            "issuer_id": "laboratorio", "key_id": "emissora",
            "public_key": base64_canonica(emissora.public_key().public_bytes_raw()),
            "purpose": "graphic-attestation", "profiles": [perfil],
            "not_before_utc": (agora - timedelta(days=1)).isoformat(),
            "not_after_utc": (agora + timedelta(days=1)).isoformat(),
        }],
        "revoked_key_ids": [], "revoked_attestation_ids": [],
    }
    imagem = {"path": "Sistema-PDV.exe", "size": 123, "sha256": "a" * 64}
    build = {
        "product_id": produto, "package_id": "pacote-1", "application_version": "0.1.0",
        "build_id": "build-1", "version_id": "v-build-1",
        "package_manifest_sha256": "b" * 64, "package_signature_sha256": "c" * 64,
        "inventory_sha256": "d" * 64, "image": imagem,
    }
    modulos = [
        {"role": papel, "file": {"path": pasta + nome, "size": 12, "sha256": "e" * 64}}
        for papel, pasta, nome in (
            ("pyside_core", "_internal/PySide6/", "QtCore.pyd"),
            ("pyside_gui", "_internal/PySide6/", "QtGui.pyd"),
            ("pyside_widgets", "_internal/PySide6/", "QtWidgets.pyd"),
            ("qpa", "_internal/PySide6/plugins/platforms/", "qwindows.dll"),
            ("qt_core", "_internal/PySide6/", "Qt6Core.dll"),
            ("qt_gui", "_internal/PySide6/", "Qt6Gui.dll"),
            ("qt_widgets", "_internal/PySide6/", "Qt6Widgets.dll"),
        )
    ]
    atestado = {
        "contract_version": 1, "attestation_id": str(uuid4()), "test_run_id": str(uuid4()),
        "started_at_utc": (agora - timedelta(minutes=2)).isoformat(),
        "finished_at_utc": (agora - timedelta(minutes=1)).isoformat(),
        "issued_at_utc": agora.isoformat(),
        "expires_at_utc": (agora + timedelta(days=90)).isoformat(),
        "build": build, "qt_platform": "windows", "qt_version": "6.12.0",
        "pyside_version": "6.12.0", "shiboken_version": "6.12.0",
        "qt_modules": modulos, "profile": perfil, "test_plan_id": "roteiro-ui",
        "test_plan_version": 1, "issuer_id": "laboratorio", "key_id": "emissora",
        "windows": {
            "family": "windows11", "edition": "pro", "release": "25H2", "build": 26200,
            "revision": 10000, "os_arch": "x64", "process_arch": "x64",
            "session": "isolated-interactive", "renderer": "vm-video",
            "resolutions": [{"width": 1920, "height": 1080}],
            "scales_percent": [100, 150], "dependencies": [],
        },
        "checks": [{"check_id": id_, "status": "PASS"} for id_ in grafica.CHECKS_GRAFICOS],
    }
    contexto = grafica.ContextoAtestadoGrafico(
        grafica.IdentidadeBuildGrafico(**{**build, "image": grafica.ArquivoGrafico(**imagem)}),
        ambiente, grafica.PERFIL_INICIAL, "roteiro-ui", 1,
        tuple(grafica.ArquivoGrafico(**item) for item in [imagem, *(m["file"] for m in modulos)]),
    )
    return SimpleNamespace(
        raiz=raiz, privadas=privadas, emissora=emissora, registro=registro, atestado=atestado,
        hora=grafica.HorarioConfiavel(agora, agora), contexto=contexto,
    )


def assinar_registro(vetor, dados, *, dominio=grafica.DOMINIO_REGISTRO, signatarios=None):
    if signatarios is None:
        signatarios = ("raiz-0", "raiz-1")
    return {
        "contract_version": 1, "root_id": vetor.raiz.root_id,
        "root_generation": vetor.raiz.root_generation,
        "signatures": [assinatura(k, vetor.privadas[k], dominio, dados) for k in signatarios],
    }


def verificar_registro(vetor, *, anterior=None):
    dados = canonico(vetor.registro)
    return grafica.validar_registro_confianca_grafica(
        dados, canonico(assinar_registro(vetor, dados)),
        raiz=vetor.raiz, horario=vetor.hora, anterior=anterior,
    )


def verificar_atestado(vetor, *, confianca=None, dominio=grafica.DOMINIO_ATESTADO):
    dados = canonico(vetor.atestado)
    envelope = {
        "contract_version": 1,
        **assinatura("emissora", vetor.emissora, dominio, dados),
    }
    return grafica.validar_atestado_grafico(
        dados, canonico(envelope), confianca=confianca or verificar_registro(vetor),
        contexto=vetor.contexto, horario=vetor.hora,
    )


def test_vetor_positivo_e_dominio_fixo(vetor):
    assert grafica.DOMINIO_REGISTRO == b"Sistema-PDV:graphic-trust:v1\x00"
    assert grafica.DOMINIO_ATESTADO == b"Sistema-PDV:graphic-attestation:v1\x00"
    confianca = verificar_registro(vetor)
    assert confianca.sha256 == hashlib.sha256(canonico(vetor.registro)).hexdigest()
    atestado = verificar_atestado(vetor, confianca=confianca)
    assert atestado.qt_platform == "windows"
    assert next(m for m in atestado.qt_modules if m.role == "qpa").file.path.endswith("/qwindows.dll")


@pytest.mark.parametrize("caso", ["um", "duplicado", "dominio", "adulterado", "estrangeiro", "malformado"])
def test_recusa_registro_sem_quorum_autentico(vetor, caso):
    dados = canonico(vetor.registro)
    envelope = assinar_registro(
        vetor, dados, dominio=grafica.DOMINIO_ATESTADO if caso == "dominio" else grafica.DOMINIO_REGISTRO,
        signatarios={"um": ("raiz-0",), "duplicado": ("raiz-0", "raiz-0")}.get(caso),
    )
    if caso == "adulterado":
        dados = canonico({**vetor.registro, "sequence": 6})
    if caso == "estrangeiro":
        envelope["signatures"][1] = assinatura(
            "raiz-z", Ed25519PrivateKey.generate(), grafica.DOMINIO_REGISTRO, dados,
        )
    if caso == "malformado":
        envelope["signatures"][1]["signature"] = "!!!"
    with pytest.raises(grafica.ContratoConfiancaGraficaError):
        grafica.validar_registro_confianca_grafica(
            dados, canonico(envelope), raiz=vetor.raiz, horario=vetor.hora, anterior=None,
        )


def test_raizes_distintas_por_material(vetor):
    uma, duas, tres = vetor.raiz.keys
    vetor.raiz = replace(vetor.raiz, keys=(uma, replace(duas, public_key=uma.public_key), tres))
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="distintas"):
        verificar_registro(vetor)


def test_sequencia_idempotente_superior_inferior_e_conflito(vetor):
    primeiro = verificar_registro(vetor)
    assert verificar_registro(vetor, anterior=primeiro) == primeiro
    vetor.registro["revoked_key_ids"] = ["revogada"]
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="digest"):
        verificar_registro(vetor, anterior=primeiro)
    vetor.registro["sequence"] = 8
    segundo = verificar_registro(vetor, anterior=primeiro)
    vetor.registro["sequence"] = 7
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="Retrocesso"):
        verificar_registro(vetor, anterior=segundo)
    vetor.registro["sequence"] = 4
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="piso"):
        verificar_registro(vetor)


@pytest.mark.parametrize("campo", ["revoked_key_ids", "revoked_attestation_ids"])
def test_revogacao_bloqueia_atestado_e_nao_pode_ser_removida(vetor, campo):
    vetor.registro[campo] = [vetor.atestado["key_id" if campo == "revoked_key_ids" else "attestation_id"]]
    anterior = verificar_registro(vetor)
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="revogado"):
        verificar_atestado(vetor, confianca=anterior)
    vetor.registro["sequence"] += 1
    vetor.registro[campo] = []
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="Revogação removida"):
        verificar_registro(vetor, anterior=anterior)


def test_material_emissor_nao_pode_voltar_com_outro_id(vetor):
    emissor, = vetor.registro["issuers"]
    anterior = verificar_registro(vetor)
    vetor.registro.update(sequence=6, issuers=[])
    anterior = verificar_registro(vetor, anterior=anterior)
    vetor.registro.update(sequence=7, issuers=[{**emissor, "key_id": "outro-id"}])
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="Identidade"):
        verificar_registro(vetor, anterior=anterior)


@pytest.mark.parametrize("caso", ["dominio", "emissor", "finalidade", "ambiente", "perfil", "produto",
                                  "build", "inventario", "checks", "plataforma", "dll", "janela"])
def test_recusas_do_atestado(vetor, caso):
    dominio = grafica.DOMINIO_ATESTADO
    if caso == "dominio":
        dominio = grafica.DOMINIO_REGISTRO
    elif caso == "emissor":
        vetor.atestado["issuer_id"] = "outro"
    elif caso == "finalidade":
        vetor.registro["issuers"][0]["purpose"] = "package-signing"
    elif caso == "ambiente":
        vetor.contexto = replace(vetor.contexto, environment_id=str(uuid4()))
    elif caso == "perfil":
        vetor.atestado["profile"] = {"profile_id": "windows11-pro-25h2-x64", "profile_version": 2}
    elif caso == "produto":
        vetor.registro["product_id"] = str(uuid4())
    elif caso == "build":
        vetor.atestado["build"]["build_id"] = "outro-build"
    elif caso == "inventario":
        vetor.atestado["qt_modules"][0]["file"]["sha256"] = "f" * 64
    elif caso == "checks":
        vetor.atestado["checks"][0]["status"] = "INCONCLUSIVE"
    elif caso == "plataforma":
        vetor.atestado["qt_platform"] = "qwindows"
    elif caso == "dll":
        vetor.atestado["qt_modules"][3]["file"]["path"] = "windows.dll"
    elif caso == "janela":
        vetor.registro["issuers"][0]["not_after_utc"] = vetor.atestado["issued_at_utc"]
    with pytest.raises(grafica.ContratoConfiancaGraficaError):
        verificar_atestado(vetor, dominio=dominio)


def test_atestado_alterado_e_emissora_sem_chave_autorizada(vetor):
    confianca = verificar_registro(vetor)
    dados = canonico(vetor.atestado)
    envelope = canonico({"contract_version": 1, **assinatura(
        "emissora", vetor.emissora, grafica.DOMINIO_ATESTADO, dados,
    )})
    adulterado = {**vetor.atestado, "test_run_id": str(uuid4())}
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="Assinatura"):
        grafica.validar_atestado_grafico(
            canonico(adulterado), envelope, confianca=confianca,
            contexto=vetor.contexto, horario=vetor.hora,
        )
    vetor.emissora = Ed25519PrivateKey.generate()
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="Assinatura"):
        verificar_atestado(vetor, confianca=confianca)


@pytest.mark.parametrize("mudanca", [
    lambda doc: doc.update(contract_version=True),
    lambda doc: doc.update(contract_version=1.0),
    lambda doc: doc.update(contract_version=2),
    lambda doc: doc.update(campo_extra=1),
    lambda doc: doc.update(attestation_id="00000000-0000-0000-0000-000000000000"),
    lambda doc: doc.update(issued_at_utc="2026-11-30T12:00:00Z"),
    lambda doc: doc["build"]["image"].update(path="../Sistema-PDV.exe"),
    lambda doc: doc["build"].update(inventory_sha256="D" * 64),
    lambda doc: doc.update(qt_modules=doc["qt_modules"] * 5),
    lambda doc: doc.update(expires_at_utc="2027-03-01T12:00:00+00:00"),
])
def test_estrutura_fechada_do_atestado(vetor, mudanca):
    mudanca(vetor.atestado)
    with pytest.raises(grafica.ContratoConfiancaGraficaError):
        grafica.ler_atestado_grafico(canonico(vetor.atestado))


@pytest.mark.parametrize("dados", [
    b'{"contract_version":1,"contract_version":1}\n',
    b"\xef\xbb\xbf{}\n", b"{}\n\n", b"{}",
    b"[" * 9 + b"0" + b"]" * 9 + b"\n",
    b" " * (64 * 1024 + 1), b'{"x":NaN}\n', b'{"x":"\\ud800"}\n',
], ids=["duplicata", "bom", "dois-lf", "sem-lf", "profundidade", "tamanho", "nan", "surrogate"])
def test_recusa_representacoes_json(dados):
    with pytest.raises(grafica.ContratoConfiancaGraficaError):
        grafica.ler_registro_confianca_grafica(dados)


def test_vigencia_limites_e_horario_confiavel(vetor):
    agora = vetor.hora.utc
    expiracao = agora + timedelta(days=14)
    assert verificar_registro(vetor)
    vetor.registro["expires_at_utc"] = (expiracao + timedelta(seconds=1)).isoformat()
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="Vigência"):
        verificar_registro(vetor)
    vetor.registro["expires_at_utc"] = expiracao.isoformat()
    vetor.hora = grafica.HorarioConfiavel(agora - timedelta(seconds=120), agora)
    assert verificar_registro(vetor)
    for horario in (
        None,
        grafica.HorarioConfiavel(agora.replace(tzinfo=None), agora),
        grafica.HorarioConfiavel(agora - timedelta(seconds=121), agora),
        grafica.HorarioConfiavel(expiracao, agora),
        grafica.HorarioConfiavel(expiracao - timedelta(seconds=120), expiracao),
    ):
        vetor.hora = horario
        with pytest.raises(grafica.ContratoConfiancaGraficaError):
            verificar_registro(vetor)


def test_atestado_expira_mesmo_apos_renovar_o_registro(vetor):
    expiracao = datetime.fromisoformat(vetor.atestado["expires_at_utc"])
    vetor.hora = grafica.HorarioConfiavel(expiracao, expiracao)
    vetor.registro.update(
        issued_at_utc=expiracao.isoformat(),
        expires_at_utc=(expiracao + timedelta(days=14)).isoformat(),
    )
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="expirado"):
        verificar_atestado(vetor)


def test_envelope_fecha_algoritmo_e_versao(vetor):
    dados = canonico(vetor.registro)
    envelope = assinar_registro(vetor, dados)
    for chave, valor in (("contract_version", 2), ("root_generation", True)):
        invalido = {**envelope, chave: valor}
        with pytest.raises(grafica.ContratoConfiancaGraficaError):
            grafica.ler_envelope_registro(canonico(invalido))
    invalido = deepcopy(envelope)
    invalido["signatures"][0]["algorithm"] = "Ed448"
    with pytest.raises(grafica.ContratoConfiancaGraficaError, match="Algoritmo"):
        grafica.ler_envelope_registro(canonico(invalido))
