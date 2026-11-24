from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization

from database.schema import VERSAO_ESQUEMA, criar_tabelas
from services.contexto_instalacao_service import (
    AMBIENTE_HOMOLOGACAO_ID,
    AMBIENTE_PRODUCAO_ID,
    PRODUTO_ID,
    AmbienteInstalacao,
    CaminhosInstalacao,
    ContextoInstalacao,
)
import services.coordenador_atualizacao_service as coordenador
from services.coordenador_atualizacao_service import (
    AncoraConfiancaAusenteError,
    DiarioAtualizacaoError,
    EstadoAtualizacao,
    ExclusividadeAtualizacaoError,
    PacoteAtualizacaoRecusadoError,
    StagingAtualizacaoError,
    TRANSICOES_ATUALIZACAO,
    inspecionar_diario_atualizacao,
    preparar_atualizacao_comercial,
)
from services.instancia_unica_service import InstanciaUnicaError
import services.manifesto_pacote_service as manifesto_service
from services.manifesto_pacote_service import (
    NOME_ASSINATURA,
    NOME_MANIFESTO,
    OrigemCompativel,
    gerar_manifesto,
    gravar_manifesto,
    serializar_json_canonico,
)
from tools.manifesto_pacote import (
    assinar_manifesto,
    gerar_chave_efemera_para_testes,
)


BUILD_ID = "win-t60-c1-teste"
CHAVE_ID = "t60-c1-efemera"
VERSAO_APP = "0.1.0"
SID_OPERADORES_TESTE = "S-1-5-21-999-888-777-666"


class BackendMutexMemoria:
    def __init__(self, *, falhar=False, abandonado=False):
        self.falhar = falhar
        self.abandonado = abandonado
        self.adquiridos = []
        self.liberados = []

    def adquirir(self, nome, **kwargs):
        if self.falhar:
            raise InstanciaUnicaError("falha simulada")
        recurso = object()
        self.adquiridos.append((nome, kwargs, recurso))
        return recurso, self.abandonado

    def liberar(self, recurso):
        self.liberados.append(recurso)


def _acl_valida(*args, owner_sid=None):
    return {
        "protected": True,
        "owner_sid": owner_sid or coordenador.SID_ADMINISTRADORES,
        "operators_sid": SID_OPERADORES_TESTE,
        "rules": [
            {
                "sid": coordenador.SID_SYSTEM,
                "rights": coordenador.DIREITO_CONTROLE_TOTAL,
                "allow": True,
                "inherited": False,
                "inherit_only": False,
            },
            {
                "sid": coordenador.SID_ADMINISTRADORES,
                "rights": coordenador.DIREITO_CONTROLE_TOTAL,
                "allow": True,
                "inherited": False,
                "inherit_only": False,
            },
            {
                "sid": SID_OPERADORES_TESTE,
                "rights": coordenador.DIREITO_LER_EXECUTAR,
                "allow": True,
                "inherited": True,
                "inherit_only": False,
            },
        ],
    }


def _criar_contexto(tmp_path: Path) -> ContextoInstalacao:
    raiz = tmp_path / "ProgramData" / "Sistema-PDV" / "Producao"
    dados = raiz / "data"
    logs = raiz / "logs"
    config = raiz / "config"
    administrativo = raiz / "administrative"
    manifests = administrativo / "manifests"
    maintenance = raiz / "maintenance"
    for diretorio in (dados, logs, config, manifests, maintenance):
        diretorio.mkdir(parents=True, exist_ok=True)
    instalacao = tmp_path / "ProgramFiles" / "Sistema-PDV" / "Producao"
    instalacao.mkdir(parents=True)
    executavel = instalacao / "Sistema-PDV.exe"
    executavel.write_bytes(b"aplicativo instalado permanece intacto")
    instalacao_id = "98dd1496-790b-4c9a-bbc5-f29d475e33b3"
    descritor = administrativo / "installation.json"
    descritor.write_text(
        json.dumps(
            {
                "contract_version": 1,
                "product_id": PRODUTO_ID,
                "environment": "PRODUCAO",
                "environment_id": AMBIENTE_PRODUCAO_ID,
                "installation_id": instalacao_id,
                "install_root": str(instalacao.resolve()),
                "executable_path": str(executavel.resolve()),
            }
        ),
        encoding="utf-8",
    )
    estado = maintenance / "state.json"
    estado.write_text(
        json.dumps(
            {
                "contract_version": 1,
                "product_id": PRODUTO_ID,
                "environment_id": AMBIENTE_PRODUCAO_ID,
                "installation_id": instalacao_id,
                "status": "IDLE",
            }
        ),
        encoding="utf-8",
    )
    banco = dados / "sistema_acougue.db"
    criar_tabelas(banco, validar_estrutura_estrita=True)
    (config / "pdv.json").write_text('{"modo":"teste"}', encoding="utf-8")
    backups = raiz / "backups"
    backups.mkdir()
    (backups / "existente.backup-test").write_bytes(b"backup preservado")
    caminhos = CaminhosInstalacao(
        raiz,
        dados,
        banco,
        logs,
        config,
        administrativo,
        descritor,
        manifests,
        maintenance,
        estado,
    )
    return ContextoInstalacao(
        PRODUTO_ID,
        AmbienteInstalacao.PRODUCAO,
        AMBIENTE_PRODUCAO_ID,
        instalacao_id,
        True,
        executavel,
        instalacao,
        caminhos,
    )


def _criar_pacote(
    tmp_path: Path,
    *,
    ambiente="PRODUCAO",
) -> tuple[Path, bytes]:
    raiz = tmp_path / "entrada-externa" / str(uuid4())
    aplicacao = raiz / "Sistema-PDV"
    (aplicacao / "_internal").mkdir(parents=True)
    (aplicacao / "Sistema-PDV.exe").write_bytes(b"candidato inerte")
    (aplicacao / "_internal" / "python314.dll").write_bytes(b"runtime inerte")
    (raiz / "build-report.json").write_text(
        json.dumps(
            {
                "aplicativo": "Sistema-PDV",
                "versao_aplicativo": VERSAO_APP,
                "build_id": BUILD_ID,
                "commit_git": "0123456789abcdef0123456789abcdef01234567",
                "executavel_sha256": "relatorio-de-teste",
                "distribuicao": "Sistema-PDV",
            }
        ),
        encoding="utf-8",
    )
    manifesto = gerar_manifesto(
        raiz,
        ambiente=ambiente,
        pacote_id=f"sistema-pdv-{ambiente.casefold()}-teste",
        versao_pacote="0.1.0",
        versao_aplicativo=VERSAO_APP,
        build_id=BUILD_ID,
        commit_git="0123456789abcdef0123456789abcdef01234567",
        origens_permitidas=(OrigemCompativel(VERSAO_APP, VERSAO_ESQUEMA),),
        versao_schema_exigida=VERSAO_ESQUEMA,
        politica_atualizacao_id="T60-SEM-MIGRACAO-V1",
        compatibilidade_anterior_declarada=True,
        referencia_homologacao="HOMOLOG-T60-C1-TESTE",
    )
    gravar_manifesto(raiz, manifesto)
    privada, publica = gerar_chave_efemera_para_testes()
    chave = tmp_path / f"chave-{uuid4()}.pem"
    chave.write_bytes(privada)
    assinar_manifesto(raiz, chave, CHAVE_ID)
    return raiz, publica


def _executar(
    pacote: Path,
    contexto: ContextoInstalacao,
    *,
    backend=None,
    gancho=None,
    operacao_id=None,
):
    return preparar_atualizacao_comercial(
        pacote,
        contexto,
        verificar_administrador=lambda: True,
        verificar_aplicativo_encerrado=lambda: True,
        backend_mutex=backend or BackendMutexMemoria(),
        gerar_operacao_id=(lambda: operacao_id) if operacao_id else None,
        ao_transicionar=gancho,
        verificar_acl_administrativa=_acl_valida,
    )


def _estado_manutencao(contexto):
    return json.loads(
        contexto.caminhos.estado_manutencao.read_text(encoding="utf-8")
    )


def _hash(caminho: Path) -> str:
    return hashlib.sha256(caminho.read_bytes()).hexdigest()


def _reescrever_diario(resultado, contexto, alterar):
    eventos_dir = resultado.diario.parent / "events"
    eventos = [
        json.loads(caminho.read_text(encoding="utf-8"))
        for caminho in sorted(eventos_dir.iterdir())
    ]
    alterar(eventos)
    hash_anterior = None
    for indice, evento in enumerate(eventos, start=1):
        evento["sequence"] = indice
        evento["previous_event_sha256"] = hash_anterior
        conteudo = serializar_json_canonico(evento) + b"\n"
        (eventos_dir / f"{indice:06d}.json").write_bytes(conteudo)
        hash_anterior = hashlib.sha256(conteudo).hexdigest()
    ultimo = eventos[-1]
    estado = json.loads(resultado.diario.read_text(encoding="utf-8"))
    estado.update(
        {
            "state": ultimo["state"],
            "sequence": len(eventos),
            "last_event_sha256": hash_anterior,
            "application_version_source": ultimo["application_version_source"],
            "schema_version_source": ultimo["schema_version_source"],
            "package_id": ultimo["package_id"],
            "build_id": ultimo["build_id"],
        }
    )
    resultado.diario.write_bytes(serializar_json_canonico(estado) + b"\n")
    manutencao = _estado_manutencao(contexto)
    manutencao["coordinator_state"] = ultimo["state"]
    manutencao["status"] = (
        "UPDATE_RESTRICTED"
        if ultimo["state"] == "RESTRICTED_MAINTENANCE"
        else ultimo["state"]
    )
    contexto.caminhos.estado_manutencao.write_bytes(
        serializar_json_canonico(manutencao) + b"\n"
    )


def _acrescentar_evento(eventos, estado, anterior):
    evento = dict(eventos[-1])
    evento["state"] = estado
    evento["previous_state"] = anterior
    evento["validation"] = f"TEST_{estado}"
    eventos.append(evento)


def test_preparacao_valida_copia_autentica_e_mantem_runtime_bloqueado(
    tmp_path,
    monkeypatch,
):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )

    resultado = _executar(pacote, contexto)

    assert resultado.estado is EstadoAtualizacao.PACKAGE_VALIDATED
    assert resultado.staging.is_dir()
    assert resultado.pacote.integridade_comprovada is True
    assert resultado.pacote.atualizacao_coordenada_autorizada is False
    assert not resultado.staging.is_relative_to(contexto.caminhos.dados)
    assert not resultado.staging.is_relative_to(contexto.caminhos.configuracao)
    assert not resultado.staging.is_relative_to(contexto.raiz_instalacao)
    assert _estado_manutencao(contexto)["status"] == "PACKAGE_VALIDATED"
    diario = inspecionar_diario_atualizacao(contexto, resultado.operacao_id)
    assert diario["state"] == "PACKAGE_VALIDATED"
    assert diario["package_id"] == resultado.pacote.pacote_id
    assert diario["build_id"] == BUILD_ID


def test_acl_administrativa_e_comprovada_antes_da_copia(tmp_path, monkeypatch):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    verificados = []

    def comprovar(caminho, grupo):
        verificados.append((caminho, grupo))
        return _acl_valida()

    resultado = preparar_atualizacao_comercial(
        pacote,
        contexto,
        verificar_administrador=lambda: True,
        verificar_aplicativo_encerrado=lambda: True,
        backend_mutex=BackendMutexMemoria(),
        verificar_acl_administrativa=comprovar,
    )

    assert [item[0].name for item in verificados] == [
        "administrative",
        "update-coordinator",
        "operations",
        resultado.operacao_id,
        "events",
        "staging",
    ]
    assert all(item[1] == "Sistema-PDV-Operadores" for item in verificados)


@pytest.mark.parametrize(
    "proprietario",
    [coordenador.SID_SYSTEM, coordenador.SID_ADMINISTRADORES],
)
def test_acl_aceita_proprietarios_administrativos_autorizados(proprietario):
    coordenador._validar_resultado_acl(
        _acl_valida(owner_sid=proprietario),
        True,
    )


@pytest.mark.parametrize(
    "modo",
    [
        "operador_explicito",
        "principal_herdado",
        "direito_generico_escrita",
        "proprietario_operacional",
        "proprietario_desconhecido",
        "proprietario_ausente",
        "falha_inspecao",
    ],
)
def test_acl_administrativa_indemonstravel_bloqueia_antes_da_copia(
    tmp_path,
    monkeypatch,
    modo,
):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )

    def recusar(*args):
        if modo == "falha_inspecao":
            raise PermissionError(modo)
        resultado = _acl_valida()
        if modo == "proprietario_operacional":
            resultado["owner_sid"] = SID_OPERADORES_TESTE
            return resultado
        if modo == "proprietario_desconhecido":
            resultado["owner_sid"] = "S-1-5-21-111-222-333-444"
            return resultado
        if modo == "proprietario_ausente":
            del resultado["owner_sid"]
            return resultado
        resultado["rules"].append(
            {
                "sid": (
                    SID_OPERADORES_TESTE
                    if modo == "operador_explicito"
                    else "S-1-5-21-111-222-333-444"
                ),
                "rights": (
                    0x40000000
                    if modo == "direito_generico_escrita"
                    else coordenador.MASCARA_ESCRITA_CONTROLE
                ),
                "allow": True,
                "inherited": modo == "principal_herdado",
                "inherit_only": False,
            }
        )
        return resultado

    with pytest.raises(StagingAtualizacaoError, match="administrativa"):
        preparar_atualizacao_comercial(
            pacote,
            contexto,
            verificar_administrador=lambda: True,
            verificar_aplicativo_encerrado=lambda: True,
            backend_mutex=BackendMutexMemoria(),
            verificar_acl_administrativa=recusar,
        )

    assert not (
        contexto.caminhos.administrativo / "update-coordinator" / "operations"
    ).exists()
    assert _estado_manutencao(contexto)["status"] == "IDLE"


def test_ancora_vazia_bloqueia_sem_criar_staging(tmp_path):
    contexto = _criar_contexto(tmp_path)
    pacote, _ = _criar_pacote(tmp_path)

    with pytest.raises(AncoraConfiancaAusenteError):
        _executar(pacote, contexto)

    assert _estado_manutencao(contexto)["status"] == "IDLE"
    assert not (contexto.caminhos.administrativo / "update-coordinator").exists()


def test_assinatura_invalida_restringe_instalacao(tmp_path, monkeypatch):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    assinatura = pacote / "package-manifest.sig"
    assinatura.write_bytes(assinatura.read_bytes()[:-2] + b"x\n")

    with pytest.raises(PacoteAtualizacaoRecusadoError):
        _executar(pacote, contexto)

    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"


def test_ambiente_divergente_e_recusado(tmp_path, monkeypatch):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path, ambiente="HOMOLOGACAO")
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )

    with pytest.raises(PacoteAtualizacaoRecusadoError):
        _executar(pacote, contexto)

    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"


def test_produto_divergente_assinado_e_recusado(tmp_path, monkeypatch):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    chave = next(tmp_path.glob("chave-*.pem"))
    privada = serialization.load_pem_private_key(chave.read_bytes(), password=None)
    manifesto = json.loads((pacote / NOME_MANIFESTO).read_text(encoding="utf-8"))
    manifesto["product"]["product_id"] = "fd2b19ee-6144-4fb2-8ff4-e3fe5ae47da7"
    (pacote / NOME_MANIFESTO).write_bytes(
        serializar_json_canonico(manifesto) + b"\n"
    )
    assinatura = json.loads(
        (pacote / NOME_ASSINATURA).read_text(encoding="utf-8")
    )
    assinatura["signature"] = base64.b64encode(
        privada.sign(serializar_json_canonico(manifesto))
    ).decode("ascii")
    (pacote / NOME_ASSINATURA).write_bytes(
        serializar_json_canonico(assinatura) + b"\n"
    )
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )

    with pytest.raises(PacoteAtualizacaoRecusadoError):
        _executar(pacote, contexto)

    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"


def test_aplicativo_em_execucao_bloqueia_antes_do_staging(tmp_path, monkeypatch):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )

    with pytest.raises(ExclusividadeAtualizacaoError, match="Feche"):
        preparar_atualizacao_comercial(
            pacote,
            contexto,
            verificar_administrador=lambda: True,
            verificar_aplicativo_encerrado=lambda: False,
            backend_mutex=BackendMutexMemoria(),
        )

    assert _estado_manutencao(contexto)["status"] == "IDLE"
    assert not (contexto.caminhos.administrativo / "update-coordinator").exists()


def test_falha_mutex_nao_altera_instalacao(tmp_path, monkeypatch):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )

    with pytest.raises(ExclusividadeAtualizacaoError):
        _executar(pacote, contexto, backend=BackendMutexMemoria(falhar=True))

    assert _estado_manutencao(contexto)["status"] == "IDLE"


def test_staging_anterior_bloqueia_e_publica_manutencao_restrita(
    tmp_path,
    monkeypatch,
):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    ocupado = (
        contexto.caminhos.administrativo
        / "update-coordinator"
        / "operations"
        / "operacao-anterior"
        / "staging"
    )
    ocupado.mkdir(parents=True)
    (ocupado / "parcial.bin").write_bytes(b"parcial")

    tentativa_nova = str(uuid4())
    with pytest.raises(StagingAtualizacaoError, match="órfã"):
        _executar(pacote, contexto, operacao_id=tentativa_nova)

    assert (ocupado / "parcial.bin").read_bytes() == b"parcial"
    manutencao = _estado_manutencao(contexto)
    assert manutencao["status"] == "UPDATE_RESTRICTED"
    assert manutencao["block_reason"] == "UPDATE_HISTORY_AMBIGUOUS"
    assert "operation_id" not in manutencao
    assert "coordinator_state" not in manutencao
    assert tentativa_nova not in contexto.caminhos.estado_manutencao.read_text(
        encoding="utf-8"
    )


def test_multiplas_operacoes_anteriores_bloqueiam_sem_fabricar_identidade(
    tmp_path,
    monkeypatch,
):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    operacoes = (
        contexto.caminhos.administrativo / "update-coordinator" / "operations"
    )
    ids_anteriores = [str(uuid4()), str(uuid4())]
    for operacao_id in ids_anteriores:
        (operacoes / operacao_id).mkdir(parents=True)
    tentativa_nova = str(uuid4())

    with pytest.raises(StagingAtualizacaoError, match="múltiplas"):
        _executar(pacote, contexto, operacao_id=tentativa_nova)

    assert sorted(item.name for item in operacoes.iterdir()) == sorted(
        ids_anteriores
    )
    manutencao = _estado_manutencao(contexto)
    assert manutencao["block_reason"] == "UPDATE_HISTORY_AMBIGUOUS"
    assert "operation_id" not in manutencao
    assert tentativa_nova not in contexto.caminhos.estado_manutencao.read_text(
        encoding="utf-8"
    )


def test_operacao_com_diario_corrompido_bloqueia_sem_reparar_historico(
    tmp_path,
    monkeypatch,
):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    operacao_anterior = str(uuid4())
    diretorio = (
        contexto.caminhos.administrativo
        / "update-coordinator"
        / "operations"
        / operacao_anterior
    )
    (diretorio / "events").mkdir(parents=True)
    (diretorio / "staging").mkdir()
    (diretorio / "state.json").write_bytes(b"{corrompido\n")
    (diretorio / "events" / "000001.json").write_bytes(b"{invalido\n")
    hashes_antes = {
        caminho.relative_to(diretorio).as_posix(): _hash(caminho)
        for caminho in diretorio.rglob("*")
        if caminho.is_file()
    }
    tentativa_nova = str(uuid4())

    with pytest.raises(StagingAtualizacaoError, match="inconsistente"):
        _executar(pacote, contexto, operacao_id=tentativa_nova)

    assert {
        caminho.relative_to(diretorio).as_posix(): _hash(caminho)
        for caminho in diretorio.rglob("*")
        if caminho.is_file()
    } == hashes_antes
    manutencao = _estado_manutencao(contexto)
    assert manutencao["block_reason"] == "UPDATE_HISTORY_AMBIGUOUS"
    assert "operation_id" not in manutencao
    assert tentativa_nova not in contexto.caminhos.estado_manutencao.read_text(
        encoding="utf-8"
    )


def test_operacao_interrompida_valida_preserva_uuid_e_estado_comprovados(
    tmp_path,
    monkeypatch,
):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    operacao_anterior = str(uuid4())
    resultado = _executar(
        pacote,
        contexto,
        operacao_id=operacao_anterior,
    )
    _reescrever_diario(
        resultado,
        contexto,
        lambda eventos: eventos.__delitem__(slice(2, None)),
    )
    eventos = resultado.diario.parent / "events"
    for caminho in tuple(eventos.iterdir()):
        if caminho.name > "000002.json":
            caminho.unlink()
    hashes_antes = {
        caminho.name: _hash(caminho) for caminho in sorted(eventos.iterdir())
    }
    tentativa_nova = str(uuid4())

    with pytest.raises(StagingAtualizacaoError, match="válida"):
        _executar(pacote, contexto, operacao_id=tentativa_nova)

    assert {
        caminho.name: _hash(caminho) for caminho in sorted(eventos.iterdir())
    } == hashes_antes
    manutencao = _estado_manutencao(contexto)
    assert manutencao["operation_id"] == operacao_anterior
    assert manutencao["coordinator_state"] == "PACKAGE_STAGED"
    assert manutencao["status"] == "UPDATE_RESTRICTED"
    assert manutencao["block_reason"] == "EXISTING_OPERATION_REQUIRES_REVIEW"
    assert tentativa_nova not in contexto.caminhos.estado_manutencao.read_text(
        encoding="utf-8"
    )
    inspecionar_diario_atualizacao(contexto, operacao_anterior)


def test_pacote_alterado_durante_copia_e_recusado(tmp_path, monkeypatch):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    copiar_original = manifesto_service._copiar_arquivo_externo_verificado
    alterado = False

    def copiar_e_alterar(item, destino):
        nonlocal alterado
        copiar_original(item, destino)
        if not alterado:
            (pacote / "arquivo-injetado.bin").write_bytes(b"mudou")
            alterado = True

    monkeypatch.setattr(
        manifesto_service,
        "_copiar_arquivo_externo_verificado",
        copiar_e_alterar,
    )

    with pytest.raises(PacoteAtualizacaoRecusadoError):
        _executar(pacote, contexto)

    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"


def test_falha_de_escrita_do_diario_mantem_restricao(tmp_path, monkeypatch):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    monkeypatch.setattr(
        coordenador,
        "_publicar_bytes_novo",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            DiarioAtualizacaoError("falha simulada")
        ),
    )

    with pytest.raises(DiarioAtualizacaoError):
        _executar(pacote, contexto)

    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"


def test_diario_corrompido_ou_ausente_falha_fechado(tmp_path, monkeypatch):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    resultado = _executar(pacote, contexto)
    resultado.diario.write_text("{corrompido", encoding="utf-8")

    with pytest.raises(DiarioAtualizacaoError):
        inspecionar_diario_atualizacao(contexto, resultado.operacao_id)

    assert _estado_manutencao(contexto)["status"] == "PACKAGE_VALIDATED"


def test_evento_ausente_no_diario_e_recusado(tmp_path, monkeypatch):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    resultado = _executar(pacote, contexto)
    eventos = resultado.diario.parent / "events"
    (eventos / "000002.json").unlink()

    with pytest.raises(DiarioAtualizacaoError):
        inspecionar_diario_atualizacao(contexto, resultado.operacao_id)

    assert _estado_manutencao(contexto)["status"] == "PACKAGE_VALIDATED"


def test_manutencao_divergente_do_diario_e_recusada(tmp_path, monkeypatch):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    resultado = _executar(pacote, contexto)
    manutencao = _estado_manutencao(contexto)
    manutencao["status"] = "IDLE"
    contexto.caminhos.estado_manutencao.write_bytes(
        serializar_json_canonico(manutencao) + b"\n"
    )

    with pytest.raises(DiarioAtualizacaoError, match="diverge"):
        inspecionar_diario_atualizacao(contexto, resultado.operacao_id)


@pytest.mark.parametrize(
    ("alterar", "mensagem"),
    [
        (
            lambda eventos: eventos[0].update(
                {"state": "PACKAGE_STAGED", "previous_state": None}
            ),
            "PREPARING",
        ),
        (
            lambda eventos: eventos[1].update(
                {"previous_state": "PACKAGE_VALIDATING"}
            ),
            "anterior",
        ),
        (
            lambda eventos: eventos[1].update(
                {"state": "PACKAGE_VALIDATED", "package_id": "pacote", "build_id": "build"}
            ),
            "transição",
        ),
        (
            lambda eventos: eventos[1].update(
                {"application_version_source": "9.9.9"}
            ),
            "identidade técnica",
        ),
        (
            lambda eventos: eventos[2].update({"schema_version_source": []}),
            "estrutura inválida",
        ),
    ],
)
def test_diario_recusa_semantica_ilegal_mesmo_com_hashes_recalculados(
    tmp_path,
    monkeypatch,
    alterar,
    mensagem,
):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    resultado = _executar(pacote, contexto)
    _reescrever_diario(resultado, contexto, alterar)

    with pytest.raises(DiarioAtualizacaoError, match=mensagem):
        inspecionar_diario_atualizacao(contexto, resultado.operacao_id)


def test_diario_recusa_evento_apos_estado_terminal_com_hashes_validos(
    tmp_path,
    monkeypatch,
):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    resultado = _executar(pacote, contexto)

    def completar_e_exceder(eventos):
        sequencia = [
            "BACKUP_VALIDATED",
            "MIGRATION_COMPLETED",
            "APPLICATION_PUBLISHED",
            "HEALTH_VALIDATED",
            "COMPLETED",
            "RESTRICTED_MAINTENANCE",
        ]
        anterior = "PACKAGE_VALIDATED"
        for estado in sequencia:
            _acrescentar_evento(eventos, estado, anterior)
            anterior = estado

    _reescrever_diario(resultado, contexto, completar_e_exceder)

    with pytest.raises(DiarioAtualizacaoError, match="terminal"):
        inspecionar_diario_atualizacao(contexto, resultado.operacao_id)


def test_diario_recusa_mudanca_de_identificador_do_pacote_com_hashes_validos(
    tmp_path,
    monkeypatch,
):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    resultado = _executar(pacote, contexto)

    def alterar_pacote(eventos):
        _acrescentar_evento(eventos, "BACKUP_VALIDATED", "PACKAGE_VALIDATED")
        eventos[-1]["build_id"] = "build-adulterado"

    _reescrever_diario(resultado, contexto, alterar_pacote)

    with pytest.raises(DiarioAtualizacaoError, match="pacote mudaram"):
        inspecionar_diario_atualizacao(contexto, resultado.operacao_id)


def test_diario_recusa_estado_corrente_com_tipo_estrutural_invalido(
    tmp_path,
    monkeypatch,
):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    resultado = _executar(pacote, contexto)
    estado = json.loads(resultado.diario.read_text(encoding="utf-8"))
    estado["sequence"] = True
    resultado.diario.write_bytes(serializar_json_canonico(estado) + b"\n")

    with pytest.raises(DiarioAtualizacaoError, match="estrutura inválida"):
        inspecionar_diario_atualizacao(contexto, resultado.operacao_id)


@pytest.mark.parametrize(
    "interromper_em",
    [
        EstadoAtualizacao.PREPARING,
        EstadoAtualizacao.PACKAGE_STAGED,
        EstadoAtualizacao.PACKAGE_VALIDATING,
        EstadoAtualizacao.PACKAGE_VALIDATED,
    ],
)
def test_interrupcao_em_transicao_mantem_manutencao_restrita(
    tmp_path,
    monkeypatch,
    interromper_em,
):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    operacao_id = str(uuid4())

    def interromper(estado):
        if estado is interromper_em:
            raise SystemExit("interrupção simulada")

    with pytest.raises(SystemExit):
        _executar(
            pacote,
            contexto,
            gancho=interromper,
            operacao_id=operacao_id,
        )

    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"
    diario = inspecionar_diario_atualizacao(contexto, operacao_id)
    assert diario["state"] == "RESTRICTED_MAINTENANCE"


def test_tentativa_repetida_apos_interrupcao_e_recusada(tmp_path, monkeypatch):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )

    operacao_existente = str(uuid4())
    with pytest.raises(SystemExit):
        _executar(
            pacote,
            contexto,
            gancho=lambda estado: (
                (_ for _ in ()).throw(SystemExit())
                if estado is EstadoAtualizacao.PACKAGE_STAGED
                else None
            ),
            operacao_id=operacao_existente,
        )

    eventos = (
        contexto.caminhos.administrativo
        / "update-coordinator"
        / "operations"
        / operacao_existente
        / "events"
    )
    hashes_antes = {
        caminho.name: _hash(caminho) for caminho in sorted(eventos.iterdir())
    }
    tentativa_nova = str(uuid4())
    with pytest.raises(StagingAtualizacaoError, match="válida"):
        _executar(pacote, contexto, operacao_id=tentativa_nova)

    operacoes = list(
        (
            contexto.caminhos.administrativo
            / "update-coordinator"
            / "operations"
        ).iterdir()
    )
    assert len(operacoes) == 1
    assert operacoes[0].name == operacao_existente
    assert {
        caminho.name: _hash(caminho) for caminho in sorted(eventos.iterdir())
    } == hashes_antes
    manutencao = _estado_manutencao(contexto)
    assert manutencao["operation_id"] == operacao_existente
    assert manutencao["coordinator_state"] == "RESTRICTED_MAINTENANCE"
    assert manutencao["block_reason"] == "EXISTING_OPERATION_REQUIRES_REVIEW"
    assert tentativa_nova not in contexto.caminhos.estado_manutencao.read_text(
        encoding="utf-8"
    )
    inspecionar_diario_atualizacao(contexto, operacao_existente)


def test_preparacao_preserva_banco_backup_config_e_executavel(
    tmp_path,
    monkeypatch,
):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    backup = contexto.caminhos.raiz_ambiente / "backups" / "existente.backup-test"
    config = contexto.caminhos.configuracao / "pdv.json"
    antes = {
        "banco": _hash(contexto.caminhos.banco),
        "backup": _hash(backup),
        "config": _hash(config),
        "exe": _hash(contexto.caminho_executavel),
    }

    _executar(pacote, contexto)

    assert _hash(contexto.caminhos.banco) == antes["banco"]
    assert _hash(backup) == antes["backup"]
    assert _hash(config) == antes["config"]
    assert _hash(contexto.caminho_executavel) == antes["exe"]


def test_modelo_declara_etapas_futuras_sem_libera_las() -> None:
    assert TRANSICOES_ATUALIZACAO[EstadoAtualizacao.PACKAGE_VALIDATED] == {
        EstadoAtualizacao.BACKUP_VALIDATED,
        EstadoAtualizacao.RESTRICTED_MAINTENANCE,
    }
    assert TRANSICOES_ATUALIZACAO[EstadoAtualizacao.HEALTH_VALIDATED] == {
        EstadoAtualizacao.COMPLETED,
        EstadoAtualizacao.RESTRICTED_MAINTENANCE,
    }
    assert not TRANSICOES_ATUALIZACAO[EstadoAtualizacao.COMPLETED]
