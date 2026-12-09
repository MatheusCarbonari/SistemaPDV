import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pytest

from services.contexto_instalacao_service import (
    AMBIENTE_HOMOLOGACAO_ID,
    AMBIENTE_PRODUCAO_ID,
    CONTRATO_IDENTIDADE_VERSAO,
    CONTRATO_MANUTENCAO_VERSAO,
    GRUPO_OPERADORES,
    PRODUTO_ID,
    AmbienteInstalacao,
    EstadoManutencaoInvalidoError,
    IdentidadeInstalacaoAusenteError,
    IdentidadeInstalacaoDivergenteError,
    RegistroInstalacao,
    obter_contrato_acl,
    resolver_contexto_instalacao,
    verificar_estado_manutencao,
)
from services.layout_publicavel_service import (
    criar_documento_integridade,
    criar_identificador_versao,
    serializar_json_canonico,
)


class RegistroMemoria:
    def __init__(self, *registros):
        self._registros = tuple(registros)

    def listar_instalacoes(self):
        return self._registros


def _criar_instalacao(
    tmp_path: Path,
    ambiente: AmbienteInstalacao,
):
    slug = "Producao" if ambiente is AmbienteInstalacao.PRODUCAO else "Homologacao"
    ambiente_id = (
        AMBIENTE_PRODUCAO_ID
        if ambiente is AmbienteInstalacao.PRODUCAO
        else AMBIENTE_HOMOLOGACAO_ID
    )
    instalacao_id = str(uuid4())
    raiz_instalacao = tmp_path / "Program Files" / f"Sistema-PDV-{slug}"
    executavel = raiz_instalacao / "Sistema-PDV" / "Sistema-PDV.exe"
    executavel.parent.mkdir(parents=True)
    executavel.write_bytes(b"executavel de teste")
    program_data = tmp_path / "ProgramData"
    administrativo = program_data / "Sistema-PDV" / slug / "administrative"
    administrativo.mkdir(parents=True)
    descriptor = {
        "contract_version": CONTRATO_IDENTIDADE_VERSAO,
        "product_id": PRODUTO_ID,
        "environment": ambiente.value,
        "environment_id": ambiente_id,
        "installation_id": instalacao_id,
        "install_root": str(raiz_instalacao.resolve()),
        "executable_path": str(executavel.resolve()),
    }
    (administrativo / "installation.json").write_text(
        json.dumps(descriptor),
        encoding="utf-8",
    )
    registro = RegistroInstalacao(
        produto_id=PRODUTO_ID,
        ambiente=ambiente.value,
        ambiente_id=ambiente_id,
        instalacao_id=instalacao_id,
        raiz_instalacao=str(raiz_instalacao.resolve()),
        caminho_executavel=str(executavel.resolve()),
    )
    return registro, executavel, program_data


def _resolver_comercial(registro, executavel, program_data):
    return resolver_contexto_instalacao(
        empacotado=True,
        caminho_executavel=executavel,
        provedor_registro=RegistroMemoria(registro),
        program_data=program_data,
        program_files=executavel.parents[2],
    )


def _gravar_estado_livre(contexto) -> None:
    contexto.caminhos.manutencao.mkdir(parents=True)
    contexto.caminhos.estado_manutencao.write_text(
        json.dumps(
            {
                "contract_version": CONTRATO_MANUTENCAO_VERSAO,
                "product_id": contexto.produto_id,
                "environment_id": contexto.ambiente_id,
                "installation_id": contexto.instalacao_id,
                "status": "IDLE",
            }
        ),
        encoding="utf-8",
    )


@pytest.mark.parametrize("caminho", [
    "maintenance/Sistema-PDV-Maintenance.exe", "installer/Sistema-PDV-Graphic-Trust.exe",
])
def test_host_estavel_resolve_identidade_sem_seletor_operacional(tmp_path, caminho):
    registro, launcher, program_data = _criar_instalacao(tmp_path, AmbienteInstalacao.HOMOLOGACAO)
    host = Path(registro.raiz_instalacao) / caminho
    host.parent.mkdir()
    host.write_bytes(b"host de teste")
    contexto = _resolver_comercial(registro, host, program_data)
    assert contexto.caminho_executavel == host
    assert contexto.caminho_inicializacao == launcher
    assert contexto.instalacao_id == registro.instalacao_id
    assert not (host.parent.parent / "active-version.json").exists()
    with pytest.raises(EstadoManutencaoInvalidoError):
        verificar_estado_manutencao(contexto)


def test_desenvolvimento_preserva_caminhos_do_repositorio(tmp_path) -> None:
    raiz = tmp_path / "repositorio"
    contexto = resolver_contexto_instalacao(
        empacotado=False,
        caminho_executavel=tmp_path / "python.exe",
        raiz_repositorio=raiz,
    )

    assert contexto.ambiente is AmbienteInstalacao.DESENVOLVIMENTO
    assert contexto.comercial is False
    assert contexto.caminhos.dados == raiz / "data"
    assert contexto.caminhos.banco == raiz / "data" / "sistema_acougue.db"
    verificar_estado_manutencao(contexto)


def test_producao_e_homologacao_possuem_identidades_e_caminhos_distintos(
    tmp_path,
) -> None:
    prod = _criar_instalacao(tmp_path / "prod", AmbienteInstalacao.PRODUCAO)
    hom = _criar_instalacao(tmp_path / "hom", AmbienteInstalacao.HOMOLOGACAO)

    contexto_prod = _resolver_comercial(*prod)
    contexto_hom = _resolver_comercial(*hom)

    assert contexto_prod.ambiente_id == AMBIENTE_PRODUCAO_ID
    assert contexto_hom.ambiente_id == AMBIENTE_HOMOLOGACAO_ID
    assert contexto_prod.instalacao_id != contexto_hom.instalacao_id
    assert contexto_prod.caminhos.banco != contexto_hom.caminhos.banco
    assert contexto_prod.caminhos.logs != contexto_hom.caminhos.logs
    assert contexto_prod.caminhos.manutencao != contexto_hom.caminhos.manutencao


def test_execucao_comercial_sem_registro_nao_cai_em_desenvolvimento(
    tmp_path,
) -> None:
    executavel = tmp_path / "Sistema-PDV.exe"
    executavel.write_bytes(b"teste")

    with pytest.raises(IdentidadeInstalacaoAusenteError):
        resolver_contexto_instalacao(
            empacotado=True,
            caminho_executavel=executavel,
            provedor_registro=RegistroMemoria(),
            program_data=tmp_path / "ProgramData",
        )


def test_descritor_divergente_do_registro_e_recusado(tmp_path) -> None:
    registro, executavel, program_data = _criar_instalacao(
        tmp_path,
        AmbienteInstalacao.PRODUCAO,
    )
    descritor = (
        program_data
        / "Sistema-PDV"
        / "Producao"
        / "administrative"
        / "installation.json"
    )
    documento = json.loads(descritor.read_text(encoding="utf-8"))
    documento["installation_id"] = str(uuid4())
    descritor.write_text(json.dumps(documento), encoding="utf-8")

    with pytest.raises(IdentidadeInstalacaoDivergenteError):
        _resolver_comercial(registro, executavel, program_data)


def test_raiz_comercial_fora_de_program_files_e_recusada(tmp_path) -> None:
    registro, executavel, program_data = _criar_instalacao(
        tmp_path,
        AmbienteInstalacao.PRODUCAO,
    )

    with pytest.raises(IdentidadeInstalacaoDivergenteError):
        resolver_contexto_instalacao(
            empacotado=True,
            caminho_executavel=executavel,
            provedor_registro=RegistroMemoria(registro),
            program_data=program_data,
            program_files=tmp_path / "outra-raiz",
        )


def test_variaveis_de_ambiente_nao_alteram_instalacao_comercial(
    tmp_path,
    monkeypatch,
) -> None:
    registro, executavel, program_data = _criar_instalacao(
        tmp_path,
        AmbienteInstalacao.PRODUCAO,
    )
    hostil = tmp_path / "controlado-pelo-usuario"
    monkeypatch.setenv("PROGRAMDATA", str(hostil))
    monkeypatch.setenv("LOCALAPPDATA", str(hostil))
    monkeypatch.setenv("SISTEMA_PDV_LOG_DIR", str(hostil))

    contexto = _resolver_comercial(registro, executavel, program_data)

    assert contexto.caminhos.raiz_ambiente.is_relative_to(program_data)
    assert not contexto.caminhos.raiz_ambiente.is_relative_to(hostil)


def test_estado_de_manutencao_deve_existir_e_estar_livre(tmp_path) -> None:
    contexto = _resolver_comercial(
        *_criar_instalacao(tmp_path, AmbienteInstalacao.PRODUCAO)
    )

    with pytest.raises(EstadoManutencaoInvalidoError):
        verificar_estado_manutencao(contexto)

    _gravar_estado_livre(contexto)
    verificar_estado_manutencao(contexto)
    documento = json.loads(
        contexto.caminhos.estado_manutencao.read_text(encoding="utf-8")
    )
    documento["status"] = "ATUALIZACAO_INCOMPLETA"
    contexto.caminhos.estado_manutencao.write_text(
        json.dumps(documento),
        encoding="utf-8",
    )

    with pytest.raises(EstadoManutencaoInvalidoError):
        verificar_estado_manutencao(contexto)


def test_contrato_acl_separa_escrita_operacional_de_controle_administrativo(
    tmp_path,
) -> None:
    contexto = _resolver_comercial(
        *_criar_instalacao(tmp_path, AmbienteInstalacao.HOMOLOGACAO)
    )

    contrato = obter_contrato_acl(contexto)

    assert contrato.grupo_operadores == GRUPO_OPERADORES
    assert contexto.caminhos.dados in contrato.gravacao_operacional
    assert contexto.caminhos.logs in contrato.gravacao_operacional
    assert contexto.caminhos.administrativo in contrato.leitura_operacional
    assert contexto.caminhos.manutencao in contrato.leitura_operacional
    assert contexto.caminhos.administrativo in contrato.controle_administrativo
    assert contexto.caminhos.manutencao in contrato.controle_administrativo
    assert contexto.caminhos.administrativo not in contrato.gravacao_operacional
    assert contexto.caminhos.manutencao not in contrato.gravacao_operacional


def test_payload_versionado_exige_seletor_ativo_e_manutencao_livre(tmp_path) -> None:
    ambiente = AmbienteInstalacao.HOMOLOGACAO
    ambiente_id = AMBIENTE_HOMOLOGACAO_ID
    instalacao_id = str(uuid4())
    raiz = tmp_path / "Program Files" / "Sistema-PDV" / "Homologacao"
    launcher = raiz / "Sistema-PDV.exe"
    launcher.parent.mkdir(parents=True)
    launcher.write_bytes(b"launcher")
    versao_id = criar_identificador_versao("0.1.0", "win-test")
    payload = raiz / "versions" / versao_id
    payload.mkdir(parents=True)
    executavel = payload / "Sistema-PDV.exe"
    executavel.write_bytes(b"payload")
    integrity_app = raiz / "maintenance" / "integrity"
    integrity_app.mkdir(parents=True)
    integridade = integrity_app / f"{versao_id}.json"
    documento_integridade = criar_documento_integridade(
        payload,
        produto_id=PRODUTO_ID,
        pacote_id="initial-win-test",
        versao_aplicativo="0.1.0",
        build_id="win-test",
    )
    integridade.write_bytes(serializar_json_canonico(documento_integridade) + b"\n")
    seletor = {
        "application_version": "0.1.0",
        "contract_version": 1,
        "product_id": PRODUTO_ID,
        "environment": ambiente.value,
        "environment_id": ambiente_id,
        "installation_id": instalacao_id,
        "version_id": versao_id,
        "package_id": "initial-win-test",
        "build_id": "win-test",
        "payload_path": f"versions/{versao_id}",
        "executable_path": f"versions/{versao_id}/Sistema-PDV.exe",
        "integrity_path": f"maintenance/integrity/{versao_id}.json",
        "integrity_sha256": hashlib.sha256(integridade.read_bytes()).hexdigest(),
    }
    (raiz / "active-version.json").write_bytes(
        serializar_json_canonico(seletor) + b"\n"
    )
    program_data = tmp_path / "ProgramData"
    administrativo = (
        program_data / "Sistema-PDV" / "Homologacao" / "administrative"
    )
    administrativo.mkdir(parents=True)
    descritor = {
        "contract_version": CONTRATO_IDENTIDADE_VERSAO,
        "product_id": PRODUTO_ID,
        "environment": ambiente.value,
        "environment_id": ambiente_id,
        "installation_id": instalacao_id,
        "install_root": str(raiz.resolve()),
        "executable_path": str(launcher.resolve()),
    }
    (administrativo / "installation.json").write_text(
        json.dumps(descritor), encoding="utf-8"
    )
    registro = RegistroInstalacao(
        PRODUTO_ID,
        ambiente.value,
        ambiente_id,
        instalacao_id,
        str(raiz.resolve()),
        str(launcher.resolve()),
    )

    contexto = resolver_contexto_instalacao(
        empacotado=True,
        caminho_executavel=executavel,
        provedor_registro=RegistroMemoria(registro),
        program_data=program_data,
        program_files=tmp_path / "Program Files",
    )

    assert contexto.caminho_executavel == executavel.resolve()
    assert contexto.caminho_inicializacao == launcher.resolve()
    with pytest.raises(EstadoManutencaoInvalidoError):
        verificar_estado_manutencao(contexto)

    seletor["version_id"] = criar_identificador_versao("0.2.0", "win-outro")
    (raiz / "active-version.json").write_bytes(
        serializar_json_canonico(seletor) + b"\n"
    )
    with pytest.raises(IdentidadeInstalacaoDivergenteError):
        resolver_contexto_instalacao(
            empacotado=True,
            caminho_executavel=executavel,
            provedor_registro=RegistroMemoria(registro),
            program_data=program_data,
            program_files=tmp_path / "Program Files",
        )
