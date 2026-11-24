import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from services.layout_publicavel_service import (
    IntegridadePayloadError,
    SeletorVersaoInvalidoError,
    criar_documento_integridade,
    criar_identificador_versao,
    serializar_json_canonico,
    validar_seletor_ativo,
)


PRODUTO_ID = "62d747d5-49e6-47f8-9371-a8377c5857e2"
AMBIENTE_ID = "296d11ce-5363-45c1-8254-838b393b70e0"


def _gravar_canonico(caminho: Path, documento: object) -> None:
    caminho.write_bytes(serializar_json_canonico(documento) + b"\n")


def _criar_layout(tmp_path: Path):
    raiz = tmp_path / "Sistema-PDV" / "Homologacao"
    versao_id = criar_identificador_versao("0.1.0", "win-abc123")
    payload = raiz / "versions" / versao_id
    payload.mkdir(parents=True)
    executavel = payload / "Sistema-PDV.exe"
    executavel.write_bytes(b"executavel confiavel")
    (payload / "_internal").mkdir()
    (payload / "_internal" / "runtime.dll").write_bytes(b"runtime")
    integridade_dir = raiz / "maintenance" / "integrity"
    integridade_dir.mkdir(parents=True)
    integridade = integridade_dir / f"{versao_id}.json"
    documento_integridade = criar_documento_integridade(
        payload,
        produto_id=PRODUTO_ID,
        pacote_id="initial-win-abc123",
        versao_aplicativo="0.1.0",
        build_id="win-abc123",
    )
    _gravar_canonico(integridade, documento_integridade)
    instalacao_id = str(uuid4())
    seletor = {
        "application_version": "0.1.0",
        "contract_version": 1,
        "product_id": PRODUTO_ID,
        "environment": "HOMOLOGACAO",
        "environment_id": AMBIENTE_ID,
        "installation_id": instalacao_id,
        "version_id": versao_id,
        "package_id": "initial-win-abc123",
        "build_id": "win-abc123",
        "payload_path": f"versions/{versao_id}",
        "executable_path": f"versions/{versao_id}/Sistema-PDV.exe",
        "integrity_path": f"maintenance/integrity/{versao_id}.json",
        "integrity_sha256": hashlib.sha256(integridade.read_bytes()).hexdigest(),
    }
    _gravar_canonico(raiz / "active-version.json", seletor)
    return raiz, executavel, seletor, instalacao_id


def _validar(raiz, instalacao_id, *, executavel_esperado=None):
    return validar_seletor_ativo(
        raiz,
        produto_id=PRODUTO_ID,
        ambiente="HOMOLOGACAO",
        ambiente_id=AMBIENTE_ID,
        instalacao_id=instalacao_id,
        executavel_esperado=executavel_esperado,
    )


def test_seletor_canonico_valida_payload_completo(tmp_path) -> None:
    raiz, executavel, _, instalacao_id = _criar_layout(tmp_path)

    selecao = _validar(raiz, instalacao_id, executavel_esperado=executavel)

    assert selecao.executavel == executavel.resolve()
    assert selecao.raiz_payload == executavel.parent.resolve()
    assert selecao.identificador_versao == "v1-gaxdclrqhj3ws3rnmfrggmjsgm"


def test_identificador_distingue_pares_com_delimitador_nos_componentes() -> None:
    primeiro = ("1.0.0-alpha", "ci--123")
    segundo = ("1.0.0-alpha--ci", "123")
    assert "--".join(primeiro) == "--".join(segundo)
    assert criar_identificador_versao(*primeiro) != criar_identificador_versao(*segundo)


def test_identificador_preserva_caixa_em_nomes_windows() -> None:
    primeiro = criar_identificador_versao("1.0.0", "Build")
    segundo = criar_identificador_versao("1.0.0", "build")
    assert primeiro.casefold() != segundo.casefold()


def test_identificador_no_limite_cabe_no_nome_do_inventario_windows() -> None:
    identificador = criar_identificador_versao("V" * 62, "B" * 64)
    assert len(f"{identificador}.json") <= 255


@pytest.mark.parametrize(
    ("campo", "valor"),
    [
        ("application_version", "0.2.0"),
        ("build_id", "win-Abc123"),
        ("version_id", "V1-GAXDCLRQHJ3WS3RNMFRGGMJSGM"),
    ],
)
def test_seletor_recalcula_identificador_dos_componentes(tmp_path, campo, valor):
    raiz, _, seletor, instalacao_id = _criar_layout(tmp_path)
    seletor[campo] = valor
    _gravar_canonico(raiz / "active-version.json", seletor)

    with pytest.raises(SeletorVersaoInvalidoError, match="identificador diverge"):
        _validar(raiz, instalacao_id)


def test_seletor_confere_versao_do_inventario_mesmo_com_hash_coerente(tmp_path):
    raiz, _, seletor, instalacao_id = _criar_layout(tmp_path)
    caminho = raiz / seletor["integrity_path"]
    inventario = json.loads(caminho.read_bytes())
    inventario["application_version"] = "0.2.0"
    _gravar_canonico(caminho, inventario)
    seletor["integrity_sha256"] = hashlib.sha256(caminho.read_bytes()).hexdigest()
    _gravar_canonico(raiz / "active-version.json", seletor)

    with pytest.raises(IntegridadePayloadError, match="diverge do seletor"):
        _validar(raiz, instalacao_id)


@pytest.mark.parametrize(
    "alteracao",
    [
        lambda doc: doc.update(payload_path="../externo"),
        lambda doc: doc.update(payload_path="C:/externo"),
        lambda doc: doc.update(executable_path="versions/x/outro.exe"),
        lambda doc: doc.update(version_id=".."),
        lambda doc: doc.update(campo_inesperado=True),
    ],
)
def test_seletor_recusa_traversal_absoluto_e_estrutura_divergente(
    tmp_path, alteracao
) -> None:
    raiz, _, seletor, instalacao_id = _criar_layout(tmp_path)
    alteracao(seletor)
    _gravar_canonico(raiz / "active-version.json", seletor)

    with pytest.raises((SeletorVersaoInvalidoError, IntegridadePayloadError)):
        _validar(raiz, instalacao_id)


def test_seletor_ausente_corrompido_ou_nao_canonico_falha_fechado(tmp_path) -> None:
    raiz, _, _, instalacao_id = _criar_layout(tmp_path)
    caminho = raiz / "active-version.json"
    caminho.unlink()
    with pytest.raises(SeletorVersaoInvalidoError):
        _validar(raiz, instalacao_id)

    caminho.write_text("{invalido", encoding="utf-8")
    with pytest.raises(SeletorVersaoInvalidoError):
        _validar(raiz, instalacao_id)

    raiz, _, seletor, instalacao_id = _criar_layout(tmp_path / "outro")
    (raiz / "active-version.json").write_text(
        json.dumps(seletor, indent=2), encoding="utf-8"
    )
    with pytest.raises(SeletorVersaoInvalidoError):
        _validar(raiz, instalacao_id)


def test_payload_ausente_adulterado_ou_com_arquivo_extra_e_recusado(tmp_path) -> None:
    raiz, executavel, _, instalacao_id = _criar_layout(tmp_path)
    executavel.write_bytes(b"alterado")
    with pytest.raises(IntegridadePayloadError):
        _validar(raiz, instalacao_id)

    raiz, executavel, _, instalacao_id = _criar_layout(tmp_path / "extra")
    (executavel.parent / "inesperado.txt").write_text("x", encoding="utf-8")
    with pytest.raises(IntegridadePayloadError):
        _validar(raiz, instalacao_id)

    raiz, executavel, _, instalacao_id = _criar_layout(tmp_path / "ausente")
    executavel.unlink()
    with pytest.raises(IntegridadePayloadError):
        _validar(raiz, instalacao_id)


def test_execucao_direta_de_versao_nao_ativa_e_recusada(tmp_path) -> None:
    raiz, executavel, _, instalacao_id = _criar_layout(tmp_path)
    outro = executavel.parent.parent / "0.2.0--win-def456" / "Sistema-PDV.exe"
    outro.parent.mkdir()
    outro.write_bytes(b"outro")

    with pytest.raises(SeletorVersaoInvalidoError):
        _validar(raiz, instalacao_id, executavel_esperado=outro)


def test_link_no_payload_e_recusado(tmp_path) -> None:
    raiz, executavel, _, instalacao_id = _criar_layout(tmp_path)
    alvo = tmp_path / "externo.dll"
    alvo.write_bytes(b"externo")
    link = executavel.parent / "_internal" / "runtime.dll"
    link.unlink()
    try:
        link.symlink_to(alvo)
    except OSError:
        pytest.skip("criação de symlink indisponível")

    with pytest.raises(IntegridadePayloadError):
        _validar(raiz, instalacao_id)


def test_hardlink_no_payload_e_recusado(tmp_path) -> None:
    raiz, executavel, _, instalacao_id = _criar_layout(tmp_path)
    hardlink = executavel.parent / "copia.exe"
    try:
        os.link(executavel, hardlink)
    except OSError:
        pytest.skip("criação de hardlink indisponível")

    with pytest.raises(IntegridadePayloadError):
        _validar(raiz, instalacao_id)
