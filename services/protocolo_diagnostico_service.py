"""Contrato de transporte do diagnóstico técnico T60-C.5C."""

from dataclasses import asdict, dataclass
import json
import re
import struct
from uuid import UUID


ARGUMENTO_DIAGNOSTICO = "--t60-diagnostico-isolado"
VARIAVEIS_CANAL = ("PDV_DIAG_PEDIDO", "PDV_DIAG_RESPOSTA", "PDV_DIAG_SUPERVISOR")
CONTRATO_DIAGNOSTICO = 1
DIAGNOSTICO_HOMOLOGADO = False
CAPACIDADE = 8192
CODIGO_RECUSA_DIAGNOSTICO = 41
CHECKS = frozenset({"pyinstaller", "extensoes_nativas", "sqlite_memoria", "schema", "qt_offscreen"})
_HASH = re.compile(r"[0-9a-f]{64}")
_IDENTIFICADOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}")
_VERSAO_SQLITE = re.compile(r"[0-9]{1,5}(?:\.[0-9]{1,5}){2}")


@dataclass(frozen=True, slots=True)
class IdentidadeProcessoDiagnostico:
    pid: int
    nascimento: int


@dataclass(frozen=True, slots=True)
class VinculoDiagnostico:
    operacao_id: str
    instalacao_id: str
    ambiente: str
    ambiente_id: str
    produto_id: str
    pacote_id: str
    versao: str
    build: str
    sha256_imagem: str
    sha256_seletor: str
    sha256_publicacao: str
    versao_schema: int
    sha256_estrutura: str


def _canonico(objeto):
    return json.dumps(objeto, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def enquadrar(objeto):
    dados = _canonico(objeto)
    if not 0 < len(dados) <= CAPACIDADE - 4:
        raise ValueError("mensagem diagnóstica excede o limite")
    return struct.pack("<I", len(dados)) + dados + bytes(CAPACIDADE - 4 - len(dados))


def decodificar(quadro):
    if len(quadro) != CAPACIDADE:
        raise ValueError("tamanho do quadro inválido")
    tamanho, = struct.unpack_from("<I", quadro)
    if not 0 < tamanho <= CAPACIDADE - 4 or any(quadro[4 + tamanho:]):
        raise ValueError("quadro ausente, truncado ou com conteúdo adicional")
    dados = quadro[4:4 + tamanho]
    objeto = json.loads(dados)
    if type(objeto) is not dict or _canonico(objeto) != dados:
        raise ValueError("documento diagnóstico não canônico")
    return objeto


def _formato(valor, padrao):
    return type(valor) is str and padrao.fullmatch(valor) is not None


def _uuid_canonico(valor):
    try:
        return type(valor) is str and str(UUID(valor)) == valor
    except ValueError:
        return False


def criar_pedido(vinculo, processo, supervisor, nonce, sid):
    return {"contrato": CONTRATO_DIAGNOSTICO, "vinculo": asdict(vinculo), "processo": asdict(processo),
            "supervisor": asdict(supervisor), "nonce": nonce, "sid": sid}


def validar_pedido(quadro, processo, supervisor, sha256_imagem):
    pedido = decodificar(quadro)
    if (
        set(pedido) != {"contrato", "vinculo", "processo", "supervisor", "nonce", "sid"}
        or type(pedido["contrato"]) is not int or pedido["contrato"] != CONTRATO_DIAGNOSTICO
        or not _formato(pedido["nonce"], _HASH)
        or not _formato(pedido["sid"], re.compile(r"S-1-15-2(?:-[0-9]{1,10}){7}"))
        or _canonico(pedido["processo"]) != _canonico(asdict(processo))
        or _canonico(pedido["supervisor"]) != _canonico(asdict(supervisor))
        or type(pedido["vinculo"]) is not dict
        or set(pedido["vinculo"]) != set(VinculoDiagnostico.__dataclass_fields__)
    ):
        raise ValueError("pedido incompatível com os processos supervisionados")
    vinculo = VinculoDiagnostico(**pedido["vinculo"])
    if (
        not _uuid_canonico(vinculo.operacao_id) or not _uuid_canonico(vinculo.instalacao_id)
        or any(not _formato(getattr(vinculo, nome), _IDENTIFICADOR) for nome in (
            "ambiente", "ambiente_id", "produto_id", "pacote_id", "versao", "build",
        ))
        or any(not _formato(getattr(vinculo, nome), _HASH) for nome in (
            "sha256_imagem", "sha256_seletor", "sha256_publicacao", "sha256_estrutura",
        ))
        or vinculo.sha256_imagem != sha256_imagem
        or type(vinculo.versao_schema) is not int or vinculo.versao_schema <= 0
    ):
        raise ValueError("vínculo de diagnóstico inválido")
    return pedido, vinculo


class RespostaDiagnosticaUnica:
    def __init__(self, pedido):
        self._pedido = _canonico(pedido)
        self._recebida = False

    def validar(self, quadro, codigo_saida):
        if self._recebida:
            raise ValueError("resposta diagnóstica repetida")
        self._recebida = True
        resposta = decodificar(quadro)
        if (
            codigo_saida != 0
            or set(resposta) != {"pedido", "verificacoes", "versao_sqlite", "plataforma_qt"}
            or _canonico(resposta["pedido"]) != self._pedido
            or type(resposta["verificacoes"]) is not list
            or resposta["verificacoes"] != sorted(CHECKS)
            or not _formato(resposta["versao_sqlite"], _VERSAO_SQLITE)
            or resposta["plataforma_qt"] != "offscreen"
        ):
            raise ValueError("resposta divergente do pedido, do runtime ou do término observado")
        return resposta
