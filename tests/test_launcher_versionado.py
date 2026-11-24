from types import SimpleNamespace

import pytest

import launcher
import maintenance_host
from services.contexto_instalacao_service import EstadoManutencaoInvalidoError
from tests.test_layout_publicavel_service import (
    AMBIENTE_ID,
    PRODUTO_ID,
    _criar_layout,
    _gravar_canonico,
)


def test_launcher_valida_manutencao_e_seletor_antes_de_iniciar(monkeypatch, tmp_path):
    ordem = []
    contexto = SimpleNamespace(
        raiz_instalacao=tmp_path,
        produto_id="produto",
        ambiente=SimpleNamespace(value="HOMOLOGACAO"),
        ambiente_id="ambiente",
        instalacao_id="instalacao",
    )
    payload = tmp_path / "versions" / "versao"
    payload.mkdir(parents=True)
    executavel = payload / "Sistema-PDV.exe"
    executavel.write_bytes(b"exe")
    monkeypatch.setattr(launcher, "obter_contexto_instalacao", lambda: contexto)
    monkeypatch.setattr(
        launcher,
        "verificar_estado_manutencao",
        lambda recebido: ordem.append("manutencao"),
    )
    monkeypatch.setattr(
        launcher,
        "validar_seletor_ativo",
        lambda *args, **kwargs: ordem.append("seletor")
        or SimpleNamespace(executavel=executavel, raiz_payload=payload),
    )
    monkeypatch.setattr(
        launcher.subprocess,
        "run",
        lambda *args, **kwargs: ordem.append("processo")
        or SimpleNamespace(returncode=7),
    )
    monkeypatch.setattr(launcher.sys, "argv", ["Sistema-PDV.exe", "--argumento"])

    assert launcher.main() == 7
    assert ordem == ["manutencao", "seletor", "processo"]


def test_launcher_nao_inicia_payload_em_manutencao(monkeypatch):
    monkeypatch.setattr(launcher, "obter_contexto_instalacao", lambda: object())
    monkeypatch.setattr(
        launcher,
        "verificar_estado_manutencao",
        lambda contexto: (_ for _ in ()).throw(
            EstadoManutencaoInvalidoError("restrita")
        ),
    )
    monkeypatch.setattr(
        launcher.subprocess,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("payload não deve iniciar")
        ),
    )
    monkeypatch.setattr(
        "services.instancia_unica_service.exibir_erro_inicializacao_segura",
        lambda mensagem: None,
    )

    assert launcher.main() == 1


@pytest.mark.parametrize(
    "transformar",
    [
        pytest.param(lambda _: 42, id="numero"),
        pytest.param(lambda _: "seletor", id="string"),
        pytest.param(lambda doc: list(doc), id="lista-de-campos-validos"),
        pytest.param(lambda _: [{}], id="lista-de-objetos"),
        pytest.param(lambda _: None, id="null"),
        pytest.param(lambda _: True, id="booleano"),
        pytest.param(
            lambda doc: {k: v for k, v in doc.items() if k != "build_id"},
            id="incompleto",
        ),
        pytest.param(lambda doc: {**doc, "extra": True}, id="campo-inesperado"),
    ],
)
def test_launcher_recusa_seletor_estruturalmente_invalido(
    monkeypatch, tmp_path, transformar
):
    raiz, _, seletor, instalacao_id = _criar_layout(tmp_path)
    _gravar_canonico(raiz / "active-version.json", transformar(seletor))
    contexto = SimpleNamespace(
        raiz_instalacao=raiz,
        produto_id=PRODUTO_ID,
        ambiente=SimpleNamespace(value="HOMOLOGACAO"),
        ambiente_id=AMBIENTE_ID,
        instalacao_id=instalacao_id,
    )
    avisos = []
    monkeypatch.setattr(launcher, "obter_contexto_instalacao", lambda: contexto)
    monkeypatch.setattr(launcher, "verificar_estado_manutencao", lambda _: None)
    monkeypatch.setattr(
        "services.instancia_unica_service.exibir_erro_inicializacao_segura",
        avisos.append,
    )

    def nao_iniciar(*args, **kwargs):
        pytest.fail("O launcher não deve iniciar o payload.")

    monkeypatch.setattr(launcher.subprocess, "run", nao_iniciar)

    assert launcher.main() == 1
    assert avisos == ["A estrutura do seletor ativo é inválida."]


def test_host_administrativo_nao_publica_operacao_mutavel(monkeypatch):
    monkeypatch.setattr(maintenance_host, "administrador_elevado", lambda: False)
    assert maintenance_host.main() == 5
    monkeypatch.setattr(maintenance_host, "administrador_elevado", lambda: True)
    assert maintenance_host.main() == 2
