"""Contratos puros de homologação gráfica do T60-C.5D.4.3.3-A."""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from services.manifesto_pacote_service import (
    ManifestoInvalidoError,
    _normalizar_caminho_relativo,
    serializar_json_canonico,
)

DOMINIO_ATESTADO = b"Sistema-PDV:graphic-attestation:v1\x00"
DOMINIO_REGISTRO = b"Sistema-PDV:graphic-trust:v1\x00"
FINALIDADE = "graphic-attestation"
MAX_ATESTADO = 32 * 1024
MAX_ASSINATURA_ATESTADO = 2 * 1024
MAX_REGISTRO = 64 * 1024
MAX_ASSINATURAS_RAIZ = 4 * 1024
MAX_PROFUNDIDADE = 8
MAX_INTEIRO = 2**63 - 1
TOLERANCIA = timedelta(seconds=120)
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}")
_HASH = re.compile(r"[0-9a-f]{64}")
_TOKENS_ESTRUTURAIS = re.compile(rb'["\\\[\]{}]')
CHECKS_GRAFICOS = (
    "encerramento_limpo", "foco_teclado", "janela_renderizada",
    "layout_dpi", "modulos_qt_verificados", "qt_windows_inicializado",
)
_MODULOS_OBRIGATORIOS = {
    "qpa": "qwindows.dll", "qt_core": "qt6core.dll", "qt_gui": "qt6gui.dll",
    "qt_widgets": "qt6widgets.dll", "pyside_core": "qtcore.pyd",
    "pyside_gui": "qtgui.pyd", "pyside_widgets": "qtwidgets.pyd",
}


class ContratoConfiancaGraficaError(ValueError):
    """Documento ou contexto insuficiente para a validação gráfica."""


@dataclass(frozen=True, slots=True, order=True)
class PerfilGrafico:
    profile_id: str
    profile_version: int


PERFIL_INICIAL = PerfilGrafico("windows11-pro-25h2-x64", 1)


@dataclass(frozen=True, slots=True)
class ResultadoEnsaio:
    check_id: str
    status: str


@dataclass(frozen=True, slots=True)
class ArquivoGrafico:
    path: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class ModuloQt:
    role: str
    file: ArquivoGrafico


@dataclass(frozen=True, slots=True)
class IdentidadeBuildGrafico:
    product_id: str
    package_id: str
    application_version: str
    build_id: str
    version_id: str
    package_manifest_sha256: str
    package_signature_sha256: str
    inventory_sha256: str
    image: ArquivoGrafico


@dataclass(frozen=True, slots=True)
class AmbienteEnsaioWindows:
    family: str
    edition: str
    release: str
    build: int
    revision: int
    os_arch: str
    process_arch: str
    session: str
    renderer: str
    resolutions: tuple[tuple[int, int], ...]
    scales_percent: tuple[int, ...]
    dependencies: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class AtestadoGraficoV1:
    attestation_id: str
    test_run_id: str
    started_at_utc: datetime
    finished_at_utc: datetime
    issued_at_utc: datetime
    expires_at_utc: datetime
    build: IdentidadeBuildGrafico
    qt_platform: str
    qt_version: str
    pyside_version: str
    shiboken_version: str
    qt_modules: tuple[ModuloQt, ...]
    windows: AmbienteEnsaioWindows
    profile: PerfilGrafico
    test_plan_id: str
    test_plan_version: int
    checks: tuple[ResultadoEnsaio, ...]
    issuer_id: str
    key_id: str


@dataclass(frozen=True, slots=True)
class ChavePublicaGrafica:
    key_id: str
    public_key: bytes


@dataclass(frozen=True, slots=True)
class EmissorGrafico:
    issuer_id: str
    key: ChavePublicaGrafica
    purpose: str
    profiles: tuple[PerfilGrafico, ...]
    not_before_utc: datetime
    not_after_utc: datetime


@dataclass(frozen=True, slots=True)
class RegistroConfiancaGraficaV1:
    root_id: str
    root_generation: int
    product_id: str
    environment_id: str
    sequence: int
    issued_at_utc: datetime
    expires_at_utc: datetime
    issuers: tuple[EmissorGrafico, ...]
    revoked_key_ids: tuple[str, ...]
    revoked_attestation_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AssinaturaGrafica:
    key_id: str
    signature: bytes


@dataclass(frozen=True, slots=True)
class EnvelopeAtestadoV1:
    signature: AssinaturaGrafica


@dataclass(frozen=True, slots=True)
class EnvelopeRegistroV1:
    root_id: str
    root_generation: int
    signatures: tuple[AssinaturaGrafica, ...]


@dataclass(frozen=True, slots=True)
class RaizGraficaConfiavel:
    """Configuração fornecida por autoridade externa aos documentos."""

    root_id: str
    root_generation: int
    product_id: str
    environment_id: str
    keys: tuple[ChavePublicaGrafica, ...]
    minimum_sequence: int
    authorized_profiles: tuple[PerfilGrafico, ...]


@dataclass(frozen=True, slots=True)
class HorarioConfiavel:
    """UTC observado e piso autenticado, estabelecidos pelo chamador."""

    utc: datetime
    last_confirmed_utc: datetime


@dataclass(frozen=True, slots=True)
class RegistroGraficoAutenticado:
    """Resultado da verificação, que pode servir de estado anterior autenticado."""

    registro: RegistroConfiancaGraficaV1
    sha256: str
    raiz: RaizGraficaConfiavel
    identidades_emissoras: tuple[tuple[str, ChavePublicaGrafica], ...]


@dataclass(frozen=True, slots=True)
class ContextoAtestadoGrafico:
    """Build, inventário e perfil esperados, provenientes de fontes confiáveis."""

    build: IdentidadeBuildGrafico
    environment_id: str
    profile: PerfilGrafico
    test_plan_id: str
    test_plan_version: int
    inventory: tuple[ArquivoGrafico, ...]


def _exigir(condicao, mensagem="Campo inválido no contrato de confiança gráfica."):
    if not condicao:
        raise ContratoConfiancaGraficaError(mensagem)


def _campos(objeto, nomes):
    _exigir(type(objeto) is dict and objeto.keys() == set(nomes.split()))
    return objeto


def _objeto_sem_duplicatas(pares):
    objeto = dict(pares)
    _exigir(len(objeto) == len(pares), "Chave JSON duplicada.")
    return objeto


def _decodificar(dados, limite):
    _exigir(type(dados) is bytes and 0 < len(dados) <= limite, "Tamanho inválido.")
    profundidade = 0
    em_string = False
    ignorar_posicao = -1
    for token in _TOKENS_ESTRUTURAIS.finditer(dados):
        valor = token.group()
        if token.start() == ignorar_posicao:
            continue
        if valor == b'"':
            em_string = not em_string
        elif em_string:
            if valor == b"\\":
                ignorar_posicao = token.start() + 1
        elif valor in (b"{", b"["):
            profundidade += 1
            _exigir(profundidade <= MAX_PROFUNDIDADE, "Aninhamento excede o limite.")
        elif valor in (b"}", b"]"):
            profundidade -= 1
            _exigir(profundidade >= 0, "Estrutura JSON inválida.")
    try:
        objeto = json.loads(dados.decode("utf-8"), object_pairs_hook=_objeto_sem_duplicatas)
        canonico = serializar_json_canonico(objeto) + b"\n"
    except (ValueError, ManifestoInvalidoError, RecursionError) as erro:
        raise ContratoConfiancaGraficaError("JSON canônico inválido.") from erro
    _exigir(canonico == dados, "JSON fora da representação canônica T60.")
    return objeto


def _inteiro(valor, minimo=1, maximo=MAX_INTEIRO):
    _exigir(type(valor) is int and minimo <= valor <= maximo)
    return valor


def _versao(objeto):
    _inteiro(objeto["contract_version"], 1, 1)


def _texto(valor, padrao=_ID):
    _exigir(type(valor) is str and padrao.fullmatch(valor) is not None)
    return valor


def _uuid(valor):
    try:
        _exigir(type(valor) is str and len(valor) == 36)
        convertido = UUID(valor)
        _exigir(convertido.int != 0 and str(convertido) == valor)
    except ValueError as erro:
        raise ContratoConfiancaGraficaError("UUID canônico inválido.") from erro
    return valor


def _instante(valor):
    _exigir(type(valor) is str and len(valor) <= 32 and valor.endswith("+00:00"))
    try:
        instante = datetime.fromisoformat(valor)
    except ValueError as erro:
        raise ContratoConfiancaGraficaError("Instante UTC inválido.") from erro
    _exigir(instante.isoformat() == valor)
    return instante


def _base64(valor, tamanho):
    _exigir(type(valor) is str and len(valor) == 4 * ((tamanho + 2) // 3))
    try:
        dados = base64.b64decode(valor, validate=True)
    except (ValueError, binascii.Error) as erro:
        raise ContratoConfiancaGraficaError("Base64 inválida.") from erro
    _exigir(len(dados) == tamanho and base64.b64encode(dados).decode("ascii") == valor)
    return dados


def _lista(valor, limite, converter, *, minimo=0):
    _exigir(type(valor) is list and minimo <= len(valor) <= limite)
    return tuple(converter(item) for item in valor)


def _ordenados_unicos(valores):
    _exigir(tuple(sorted(set(valores))) == valores, "Lista fora de ordem ou duplicada.")
    return valores


def _perfil(objeto):
    _campos(objeto, "profile_id profile_version")
    perfil = PerfilGrafico(_texto(objeto["profile_id"]), _inteiro(objeto["profile_version"]))
    _exigir(perfil == PERFIL_INICIAL, "Perfil gráfico desconhecido.")
    return perfil


def _perfil_inicial_exato(perfil):
    return (type(perfil) is PerfilGrafico and type(perfil.profile_version) is int
            and perfil == PERFIL_INICIAL)


def _arquivo(objeto):
    _campos(objeto, "path size sha256")
    caminho = objeto["path"]
    _exigir(type(caminho) is str and len(caminho) <= 240)
    try:
        _normalizar_caminho_relativo(caminho)
    except ValueError as erro:
        raise ContratoConfiancaGraficaError("Caminho de artefato inválido.") from erro
    return ArquivoGrafico(caminho, _inteiro(objeto["size"]), _texto(objeto["sha256"], _HASH))


def _build(objeto):
    campos_id = "product_id package_id application_version build_id version_id".split()
    campos_hash = "package_manifest_sha256 package_signature_sha256 inventory_sha256".split()
    _campos(objeto, " ".join((*campos_id, *campos_hash, "image")))
    return IdentidadeBuildGrafico(
        _uuid(objeto["product_id"]),
        *(_texto(objeto[nome]) for nome in campos_id[1:]),
        *(_texto(objeto[nome], _HASH) for nome in campos_hash),
        _arquivo(objeto["image"]),
    )


def _modulo(objeto):
    _campos(objeto, "role file")
    return ModuloQt(_texto(objeto["role"]), _arquivo(objeto["file"]))


def _resultado(objeto):
    _campos(objeto, "check_id status")
    _exigir(objeto["status"] in ("PASS", "FAIL", "INCONCLUSIVE"))
    return ResultadoEnsaio(_texto(objeto["check_id"]), objeto["status"])


def _resolucao(objeto):
    _campos(objeto, "width height")
    return (_inteiro(objeto["width"], 1, 32768), _inteiro(objeto["height"], 1, 32768))


def _dependencia(objeto):
    _campos(objeto, "dependency_id version")
    return (_texto(objeto["dependency_id"]), _texto(objeto["version"]))


def _windows(objeto):
    _campos(objeto, "family edition release build revision os_arch process_arch "
                    "session renderer resolutions scales_percent dependencies")
    ambiente = AmbienteEnsaioWindows(
        *(_texto(objeto[nome]) for nome in ("family", "edition", "release")),
        _inteiro(objeto["build"]), _inteiro(objeto["revision"], 0),
        *(_texto(objeto[nome]) for nome in ("os_arch", "process_arch", "session", "renderer")),
        _ordenados_unicos(_lista(objeto["resolutions"], 16, _resolucao, minimo=1)),
        _ordenados_unicos(_lista(objeto["scales_percent"], 16, lambda x: _inteiro(x, 100, 500))),
        _lista(objeto["dependencies"], 32, _dependencia),
    )
    _ordenados_unicos(tuple(nome for nome, _ in ambiente.dependencies))
    return ambiente


def ler_atestado_grafico(dados: bytes) -> AtestadoGraficoV1:
    doc = _campos(_decodificar(dados, MAX_ATESTADO),
                  "contract_version attestation_id test_run_id started_at_utc finished_at_utc "
                  "issued_at_utc expires_at_utc build qt_platform qt_version pyside_version "
                  "shiboken_version qt_modules windows profile test_plan_id test_plan_version "
                  "checks issuer_id key_id")
    _versao(doc)
    atestado = AtestadoGraficoV1(
        _uuid(doc["attestation_id"]), _uuid(doc["test_run_id"]),
        *(_instante(doc[nome]) for nome in
          ("started_at_utc", "finished_at_utc", "issued_at_utc", "expires_at_utc")),
        _build(doc["build"]),
        *(_texto(doc[nome]) for nome in ("qt_platform", "qt_version", "pyside_version", "shiboken_version")),
        _lista(doc["qt_modules"], 32, _modulo, minimo=len(_MODULOS_OBRIGATORIOS)),
        _windows(doc["windows"]), _perfil(doc["profile"]),
        _texto(doc["test_plan_id"]), _inteiro(doc["test_plan_version"]),
        _lista(doc["checks"], 32, _resultado),
        _texto(doc["issuer_id"]), _texto(doc["key_id"]),
    )
    _exigir(atestado.started_at_utc <= atestado.finished_at_utc <= atestado.issued_at_utc)
    _validar_duracao(atestado.issued_at_utc, atestado.expires_at_utc, 90)
    _exigir(tuple(item.check_id for item in atestado.checks) == CHECKS_GRAFICOS)
    _ordenados_unicos(tuple(item.role for item in atestado.qt_modules))
    _exigir(len({item.file.path.casefold() for item in atestado.qt_modules}) == len(atestado.qt_modules))
    modulos = {item.role: item.file.path.rsplit("/", 1)[-1].casefold() for item in atestado.qt_modules}
    _exigir(atestado.qt_platform == "windows" and all(
        modulos.get(papel) == nome for papel, nome in _MODULOS_OBRIGATORIOS.items()
    ), "Plataforma ou módulos Qt incompatíveis.")
    ambiente = atestado.windows
    _exigir(
        (ambiente.family, ambiente.edition, ambiente.release, ambiente.build,
         ambiente.os_arch, ambiente.process_arch, ambiente.session)
        == ("windows11", "pro", "25H2", 26200, "x64", "x64", "isolated-interactive")
        and {100, 150} <= set(ambiente.scales_percent),
        "O ambiente declarado não satisfaz o perfil inicial.",
    )
    return atestado


def _emissor(objeto):
    _campos(objeto, "issuer_id key_id public_key purpose profiles not_before_utc not_after_utc")
    emissor = EmissorGrafico(
        _texto(objeto["issuer_id"]),
        ChavePublicaGrafica(_texto(objeto["key_id"]), _base64(objeto["public_key"], 32)),
        _texto(objeto["purpose"]),
        _ordenados_unicos(_lista(objeto["profiles"], 16, _perfil, minimo=1)),
        _instante(objeto["not_before_utc"]), _instante(objeto["not_after_utc"]),
    )
    _exigir(emissor.purpose == FINALIDADE and emissor.not_before_utc < emissor.not_after_utc)
    return emissor


def ler_registro_confianca_grafica(dados: bytes) -> RegistroConfiancaGraficaV1:
    doc = _campos(_decodificar(dados, MAX_REGISTRO),
                  "contract_version root_id root_generation product_id environment_id sequence "
                  "issued_at_utc expires_at_utc issuers revoked_key_ids revoked_attestation_ids")
    _versao(doc)
    registro = RegistroConfiancaGraficaV1(
        _texto(doc["root_id"]), _inteiro(doc["root_generation"]), _uuid(doc["product_id"]),
        _uuid(doc["environment_id"]), _inteiro(doc["sequence"]),
        _instante(doc["issued_at_utc"]), _instante(doc["expires_at_utc"]),
        _lista(doc["issuers"], 32, _emissor),
        _ordenados_unicos(_lista(doc["revoked_key_ids"], 512, _texto)),
        _ordenados_unicos(_lista(doc["revoked_attestation_ids"], 512, _uuid)),
    )
    _validar_duracao(registro.issued_at_utc, registro.expires_at_utc, 14)
    _ordenados_unicos(tuple(item.key.key_id for item in registro.issuers))
    _exigir(len({item.key.public_key for item in registro.issuers}) == len(registro.issuers))
    return registro


def _assinatura(objeto):
    _exigir(objeto["algorithm"] == "Ed25519", "Algoritmo de assinatura desconhecido.")
    return AssinaturaGrafica(_texto(objeto["key_id"]), _base64(objeto["signature"], 64))


def ler_envelope_atestado(dados: bytes) -> EnvelopeAtestadoV1:
    doc = _campos(_decodificar(dados, MAX_ASSINATURA_ATESTADO),
                  "contract_version key_id algorithm signature")
    _versao(doc)
    return EnvelopeAtestadoV1(_assinatura(doc))


def ler_envelope_registro(dados: bytes) -> EnvelopeRegistroV1:
    doc = _campos(_decodificar(dados, MAX_ASSINATURAS_RAIZ),
                  "contract_version root_id root_generation signatures")
    _versao(doc)
    assinaturas = _lista(doc["signatures"], 3,
                         lambda item: _assinatura(_campos(item, "key_id algorithm signature")),
                         minimo=2)
    _ordenados_unicos(tuple(item.key_id for item in assinaturas))
    return EnvelopeRegistroV1(_texto(doc["root_id"]), _inteiro(doc["root_generation"]), assinaturas)


def _validar_duracao(emissao, expiracao, dias):
    _exigir(timedelta(0) < expiracao - emissao <= timedelta(days=dias),
            "Vigência fora do limite do contrato.")


def _vigencia(emissao, expiracao, horario):
    _exigir(type(horario) is HorarioConfiavel, "Horário confiável não informado.")
    agora, piso = horario.utc, horario.last_confirmed_utc
    _exigir(all(type(x) is datetime and x.tzinfo is timezone.utc for x in (agora, piso)),
            "Horário UTC confiável não informado.")
    _exigir(piso - agora <= TOLERANCIA, "Retrocesso do relógio.")
    _exigir(emissao - agora <= TOLERANCIA and max(agora, piso) < expiracao,
            "Documento futuro ou expirado.")


def _verificar_assinatura(assinatura, chave, dominio, dados):
    try:
        Ed25519PublicKey.from_public_bytes(chave).verify(assinatura.signature, dominio + dados)
    except (InvalidSignature, ValueError) as erro:
        raise ContratoConfiancaGraficaError("Assinatura gráfica inválida.") from erro


def _chaves_raiz(raiz):
    _exigir(type(raiz) is RaizGraficaConfiavel and type(raiz.keys) is tuple and len(raiz.keys) == 3,
            "Raiz externa de três chaves não comprovada.")
    for chave in raiz.keys:
        _exigir(type(chave) is ChavePublicaGrafica)
        _texto(chave.key_id)
        _exigir(type(chave.public_key) is bytes and len(chave.public_key) == 32)
    chaves = {chave.key_id: chave.public_key for chave in raiz.keys}
    _exigir(len(chaves) == len(set(chaves.values())) == 3, "Chaves da raiz não são distintas.")
    _texto(raiz.root_id)
    _uuid(raiz.product_id)
    _uuid(raiz.environment_id)
    _inteiro(raiz.root_generation)
    _inteiro(raiz.minimum_sequence)
    _exigir(type(raiz.authorized_profiles) is tuple and len(raiz.authorized_profiles) == 1
            and _perfil_inicial_exato(raiz.authorized_profiles[0]))
    return chaves


def validar_registro_confianca_grafica(
    dados: bytes, assinatura: bytes, *, raiz: RaizGraficaConfiavel,
    horario: HorarioConfiavel, anterior: RegistroGraficoAutenticado | None,
) -> RegistroGraficoAutenticado:
    """Valida um snapshot contra a raiz externa e o estado autenticado anterior."""
    chaves = _chaves_raiz(raiz)
    registro = ler_registro_confianca_grafica(dados)
    envelope = ler_envelope_registro(assinatura)
    _exigir(
        (envelope.root_id, envelope.root_generation)
        == (registro.root_id, registro.root_generation)
        == (raiz.root_id, raiz.root_generation)
        and (registro.product_id, registro.environment_id) == (raiz.product_id, raiz.environment_id),
        "Registro ou envelope fora do escopo da raiz.",
    )
    for item in envelope.signatures:
        _exigir(item.key_id in chaves, "Raiz signatária desconhecida.")
        _verificar_assinatura(item, chaves[item.key_id], DOMINIO_REGISTRO, dados)
    for emissor in registro.issuers:
        _exigir(
            emissor.key.key_id not in chaves and emissor.key.public_key not in chaves.values()
            and set(emissor.profiles) <= set(raiz.authorized_profiles),
            "Chave emissora ou perfil fora do escopo.",
        )
    _vigencia(registro.issued_at_utc, registro.expires_at_utc, horario)
    resumo = hashlib.sha256(dados).hexdigest()
    _exigir(registro.sequence >= raiz.minimum_sequence, "Sequência inferior ao piso provisionado.")
    if anterior is not None:
        _validar_sucessao(registro, resumo, raiz, anterior)
    identidades = _vincular_identidades_emissoras(registro, anterior)
    return RegistroGraficoAutenticado(registro, resumo, raiz, identidades)


def _validar_sucessao(registro, resumo, raiz, anterior):
    _exigir(type(anterior) is RegistroGraficoAutenticado and anterior.raiz == raiz,
            "Estado anterior fora do escopo da raiz ativa.")
    previo = anterior.registro
    _exigir(registro.sequence >= previo.sequence, "Retrocesso da sequência.")
    _exigir(registro.sequence > previo.sequence or resumo == anterior.sha256,
            "Conflito de digest na mesma sequência.")
    _exigir(set(previo.revoked_key_ids) <= set(registro.revoked_key_ids)
            and set(previo.revoked_attestation_ids) <= set(registro.revoked_attestation_ids),
            "Revogação removida do registro.")


def _vincular_identidades_emissoras(registro, anterior):
    conhecidas = anterior.identidades_emissoras if anterior is not None else ()
    anteriores = {chave.key_id: (emissor, chave) for emissor, chave in conhecidas}
    ids_anteriores = {chave.public_key: chave.key_id for _, chave in conhecidas}
    for item in registro.issuers:
        identidade = (item.issuer_id, item.key)
        _exigir(anteriores.get(item.key.key_id, identidade) == identidade
                and ids_anteriores.get(item.key.public_key, item.key.key_id) == item.key.key_id,
                "Identidade da chave emissora mudou.")
        anteriores[item.key.key_id] = identidade
    return tuple(anteriores[key_id] for key_id in sorted(anteriores))


def validar_atestado_grafico(
    dados: bytes, assinatura: bytes, *, confianca: RegistroGraficoAutenticado,
    contexto: ContextoAtestadoGrafico, horario: HorarioConfiavel,
) -> AtestadoGraficoV1:
    """Verifica a prova gráfica para a identidade esperada pelo chamador."""
    _exigir(
        type(confianca) is RegistroGraficoAutenticado
        and type(confianca.registro) is RegistroConfiancaGraficaV1
        and type(contexto) is ContextoAtestadoGrafico
        and type(contexto.build) is IdentidadeBuildGrafico
        and _perfil_inicial_exato(contexto.profile)
        and type(contexto.test_plan_version) is int
        and type(contexto.inventory) is tuple
        and all(type(item) is ArquivoGrafico and type(item.path) is str
                for item in contexto.inventory),
        "Contexto autenticado insuficiente.",
    )
    registro = confianca.registro
    _vigencia(registro.issued_at_utc, registro.expires_at_utc, horario)
    atestado = ler_atestado_grafico(dados)
    envelope = ler_envelope_atestado(assinatura)
    _exigir(envelope.signature.key_id == atestado.key_id
            and atestado.key_id not in registro.revoked_key_ids
            and atestado.attestation_id not in registro.revoked_attestation_ids,
            "Chave divergente ou atestado revogado.")
    emissor = next((item for item in registro.issuers if item.key.key_id == atestado.key_id), None)
    _exigir(emissor is not None and emissor.issuer_id == atestado.issuer_id
            and emissor.purpose == FINALIDADE and atestado.profile in emissor.profiles,
            "Emissor não autorizado para a homologação.")
    _verificar_assinatura(envelope.signature, emissor.key.public_key, DOMINIO_ATESTADO, dados)
    _vigencia(atestado.issued_at_utc, atestado.expires_at_utc, horario)
    _exigir(emissor.not_before_utc <= atestado.issued_at_utc < emissor.not_after_utc,
            "Atestado emitido fora da janela da chave.")
    _exigir(registro.product_id == atestado.build.product_id
            and registro.environment_id == contexto.environment_id
            and atestado.build == contexto.build and atestado.profile == contexto.profile
            and (atestado.test_plan_id, atestado.test_plan_version)
            == (contexto.test_plan_id, contexto.test_plan_version)
            and all(item.status == "PASS" for item in atestado.checks),
            "Atestado divergente do build, escopo ou roteiro esperado.")
    inventario = {item.path.casefold(): item for item in contexto.inventory}
    _exigir(len(inventario) == len(contexto.inventory) and all(
        inventario.get(item.path.casefold()) == item
        for item in (atestado.build.image, *(modulo.file for modulo in atestado.qt_modules))
    ), "Imagem ou módulo Qt diverge do inventário autenticado.")
    return atestado
