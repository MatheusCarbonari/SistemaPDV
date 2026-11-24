from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization

from database.schema import VERSAO_ESQUEMA, criar_tabelas
import database.migracoes as migracoes_service
from database.migracoes import (
    DeclaracaoCompatibilidade,
    HomologacaoCompatibilidade,
    MigracaoVersionada,
)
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
    BackupPreAtualizacaoError,
    CoordenadorAtualizacaoError,
    DiarioAtualizacaoError,
    EstadoAtualizacao,
    ExclusividadeAtualizacaoError,
    MigracaoCoordenadaError,
    PacoteAtualizacaoRecusadoError,
    StagingAtualizacaoError,
    TRANSICOES_ATUALIZACAO,
    avancar_backup_pre_atualizacao,
    avancar_migracao_coordenada,
    inspecionar_evidencia_backup_pre_atualizacao,
    inspecionar_evidencia_migracao_coordenada,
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
    versao_origem=VERSAO_ESQUEMA,
    versao_destino=VERSAO_ESQUEMA,
    migracoes=(),
    politica_atualizacao="T60-SEM-MIGRACAO-V1",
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
        origens_permitidas=(OrigemCompativel(VERSAO_APP, versao_origem),),
        versao_schema_exigida=versao_destino,
        politica_atualizacao_id=politica_atualizacao,
        compatibilidade_anterior_declarada=True,
        referencia_homologacao="HOMOLOG-T60-C1-TESTE",
        migracoes_schema=migracoes,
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


def _avancar_backup(
    operacao_id,
    contexto,
    *,
    backend=None,
    gancho=None,
    criar_copia=coordenador.criar_copia_sqlite_consistente,
):
    return avancar_backup_pre_atualizacao(
        operacao_id,
        contexto,
        verificar_administrador=lambda: True,
        verificar_aplicativo_encerrado=lambda: True,
        backend_mutex=backend or BackendMutexMemoria(),
        verificar_acl_administrativa=_acl_valida,
        ao_avancar=gancho,
        criar_copia=criar_copia,
    )


def _avancar_migracao(
    operacao_id,
    contexto,
    *,
    backend=None,
    gancho=None,
):
    return avancar_migracao_coordenada(
        operacao_id,
        contexto,
        verificar_administrador=lambda: True,
        verificar_aplicativo_encerrado=lambda: True,
        backend_mutex=backend or BackendMutexMemoria(),
        verificar_acl_administrativa=_acl_valida,
        ao_avancar=gancho,
    )


def _estado_manutencao(contexto):
    return json.loads(
        contexto.caminhos.estado_manutencao.read_text(encoding="utf-8")
    )


def _hash(caminho: Path) -> str:
    return hashlib.sha256(caminho.read_bytes()).hexdigest()


def _preparar_operacao_backup(tmp_path, monkeypatch):
    contexto = _criar_contexto(tmp_path)
    pacote, publica = _criar_pacote(tmp_path)
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    preparacao = _executar(pacote, contexto)
    return contexto, pacote, preparacao


def _substituir_por_fixture_historica(contexto, versao):
    contexto.caminhos.banco.unlink()
    conexao = sqlite3.connect(contexto.caminhos.banco)
    try:
        for migracao in migracoes_service.MIGRACOES:
            if migracao.destino > versao:
                break
            migracao.aplicar(conexao)
            conexao.execute(f"PRAGMA user_version = {migracao.destino}")
        conexao.commit()
    finally:
        conexao.close()


def _homologar_migracao_historica(monkeypatch, versao_origem=9):
    homologadas = []
    for item in migracoes_service.MIGRACOES:
        if item.origem < versao_origem:
            homologadas.append(item)
            continue
        homologadas.append(
            MigracaoVersionada(
                item.origem,
                item.destino,
                item.identificador,
                item.aplicar,
                False,
                DeclaracaoCompatibilidade.COMPATIVEL,
                HomologacaoCompatibilidade(VERSAO_APP, "HOMOLOG-T60-C3-TESTE"),
            )
        )
    monkeypatch.setattr(migracoes_service, "MIGRACOES", tuple(homologadas))
    return tuple(homologadas)


def _preparar_operacao_migracao(
    tmp_path,
    monkeypatch,
    *,
    versao_origem=VERSAO_ESQUEMA,
    versao_destino=VERSAO_ESQUEMA,
    migracoes=(),
    politica_atualizacao="T60-SEM-MIGRACAO-V1",
):
    contexto = _criar_contexto(tmp_path)
    if versao_origem != VERSAO_ESQUEMA:
        _substituir_por_fixture_historica(contexto, versao_origem)
    pacote, publica = _criar_pacote(
        tmp_path,
        versao_origem=versao_origem,
        versao_destino=versao_destino,
        migracoes=migracoes,
        politica_atualizacao=politica_atualizacao,
    )
    monkeypatch.setattr(
        manifesto_service,
        "CHAVES_PUBLICAS_COMERCIAIS",
        {CHAVE_ID: publica},
    )
    preparacao = _executar(pacote, contexto)
    backup = _avancar_backup(preparacao.operacao_id, contexto)
    return contexto, pacote, preparacao, backup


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


def test_backup_pre_atualizacao_valido_encadeia_evidencia_e_estado(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)

    resultado = _avancar_backup(
        preparacao.operacao_id,
        contexto,
    )

    assert resultado.estado is EstadoAtualizacao.BACKUP_VALIDATED
    assert resultado.backup.is_file()
    assert resultado.evidencia.is_file()
    assert resultado.tamanho_bytes == resultado.backup.stat().st_size
    assert resultado.sha256 == _hash(resultado.backup)
    evidencia = inspecionar_evidencia_backup_pre_atualizacao(
        contexto,
        preparacao.operacao_id,
    )
    assert evidencia.sha256 == resultado.sha256
    assert evidencia.instalacao_id == contexto.instalacao_id
    assert evidencia.versao_schema == VERSAO_ESQUEMA
    diario = inspecionar_diario_atualizacao(
        contexto,
        preparacao.operacao_id,
    )
    assert diario["state"] == "BACKUP_VALIDATED"
    assert _estado_manutencao(contexto)["status"] == "BACKUP_VALIDATED"


def test_evidencia_adulterada_e_recusada_sem_restaurar_backup(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)
    resultado = _avancar_backup(preparacao.operacao_id, contexto)
    backup_antes = _hash(resultado.backup)
    documento = json.loads(resultado.evidencia.read_text(encoding="utf-8"))
    documento["sha256"] = "0" * 64
    resultado.evidencia.write_bytes(serializar_json_canonico(documento) + b"\n")

    with pytest.raises(BackupPreAtualizacaoError, match="diverge"):
        inspecionar_evidencia_backup_pre_atualizacao(
            contexto,
            preparacao.operacao_id,
        )

    assert _hash(resultado.backup) == backup_antes


def test_backup_pre_atualizacao_inclui_commit_presente_no_wal(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)
    conexao = sqlite3.connect(contexto.caminhos.banco)
    try:
        assert conexao.execute("PRAGMA journal_mode = WAL").fetchone()[0] == "wal"
        conexao.execute("PRAGMA wal_autocheckpoint = 0")
        categoria_id = conexao.execute(
            "INSERT INTO categorias (nome, nome_chave) VALUES ('Geral', 'geral')"
        ).lastrowid
        conexao.execute(
            """
            INSERT INTO produtos (
                codigo, nome, categoria_id, forma_venda,
                preco_venda_centavos, origem
            ) VALUES ('t60c2-wal', 'Produto WAL', ?, 'UNIDADE', 2300, 'COMPRADO')
            """,
            (categoria_id,),
        )
        conexao.commit()

        resultado = _avancar_backup(preparacao.operacao_id, contexto)
    finally:
        conexao.close()

    copia = sqlite3.connect(resultado.backup)
    try:
        assert copia.execute(
            "SELECT nome FROM produtos WHERE codigo = 't60c2-wal'"
        ).fetchone() == ("Produto WAL",)
    finally:
        copia.close()


def test_backup_pre_atualizacao_preserva_arquivos_operacionais(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)
    backup_existente = (
        contexto.caminhos.raiz_ambiente / "backups" / "existente.backup-test"
    )
    configuracao = contexto.caminhos.configuracao / "pdv.json"
    antes = {
        "banco": _hash(contexto.caminhos.banco),
        "backup": _hash(backup_existente),
        "config": _hash(configuracao),
        "exe": _hash(contexto.caminho_executavel),
    }

    _avancar_backup(preparacao.operacao_id, contexto)

    assert _hash(contexto.caminhos.banco) == antes["banco"]
    assert _hash(backup_existente) == antes["backup"]
    assert _hash(configuracao) == antes["config"]
    assert _hash(contexto.caminho_executavel) == antes["exe"]


def test_backup_corrompido_apos_publicacao_restringe_e_preserva_evidencia(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)

    def corromper(etapa):
        if etapa == "BACKUP_PUBLISHED":
            caminho = (
                preparacao.diario.parent
                / "backup"
                / "pre-update.sqlite3"
            )
            caminho.write_bytes(b"sqlite corrompido")

    with pytest.raises(BackupPreAtualizacaoError):
        _avancar_backup(
            preparacao.operacao_id,
            contexto,
            gancho=corromper,
        )

    diretorio = preparacao.diario.parent / "backup"
    assert (diretorio / "pre-update.sqlite3").read_bytes() == b"sqlite corrompido"
    assert (diretorio / "backup-evidence.json").is_file()
    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"


def test_schema_divergente_antes_do_backup_restringe_sem_migrar(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)
    conexao = sqlite3.connect(contexto.caminhos.banco)
    try:
        conexao.execute("PRAGMA user_version = 9")
        conexao.commit()
    finally:
        conexao.close()

    with pytest.raises(BackupPreAtualizacaoError):
        _avancar_backup(preparacao.operacao_id, contexto)

    conexao = sqlite3.connect(contexto.caminhos.banco)
    try:
        assert conexao.execute("PRAGMA user_version").fetchone()[0] == 9
    finally:
        conexao.close()
    assert not (preparacao.diario.parent / "backup").exists()
    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"


@pytest.mark.parametrize("falha", [OSError("sem espaço"), PermissionError("negado")])
def test_falha_de_escrita_do_backup_restringe_sem_repetir(
    tmp_path,
    monkeypatch,
    falha,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)

    def falhar(*args, **kwargs):
        raise falha

    with pytest.raises(BackupPreAtualizacaoError):
        _avancar_backup(
            preparacao.operacao_id,
            contexto,
            criar_copia=falhar,
        )

    assert (preparacao.diario.parent / "backup").is_dir()
    assert not (preparacao.diario.parent / "backup" / "pre-update.sqlite3").exists()
    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"
    with pytest.raises(BackupPreAtualizacaoError):
        _avancar_backup(preparacao.operacao_id, contexto)


def test_staging_adulterado_impede_backup_e_restringe_operacao(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)
    executavel = preparacao.staging / "Sistema-PDV" / "Sistema-PDV.exe"
    executavel.write_bytes(b"candidato adulterado")

    with pytest.raises(PacoteAtualizacaoRecusadoError):
        _avancar_backup(preparacao.operacao_id, contexto)

    assert not (preparacao.diario.parent / "backup").exists()
    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"


def test_diario_divergente_impede_backup_sem_acrescentar_evento(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)
    eventos = preparacao.diario.parent / "events"
    ultimo = sorted(eventos.iterdir())[-1]
    conteudo = json.loads(ultimo.read_text(encoding="utf-8"))
    conteudo["previous_state"] = "PREPARING"
    ultimo.write_bytes(serializar_json_canonico(conteudo) + b"\n")
    quantidade_antes = len(tuple(eventos.iterdir()))

    with pytest.raises(DiarioAtualizacaoError):
        _avancar_backup(preparacao.operacao_id, contexto)

    assert len(tuple(eventos.iterdir())) == quantidade_antes
    assert not (preparacao.diario.parent / "backup").exists()


def test_manutencao_divergente_impede_continuacao_do_backup(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)
    manutencao = _estado_manutencao(contexto)
    manutencao["operation_id"] = str(uuid4())
    contexto.caminhos.estado_manutencao.write_bytes(
        serializar_json_canonico(manutencao) + b"\n"
    )

    with pytest.raises(DiarioAtualizacaoError, match="diverge"):
        _avancar_backup(preparacao.operacao_id, contexto)

    assert not (preparacao.diario.parent / "backup").exists()


@pytest.mark.parametrize("administrador,encerrado", [(False, True), (True, False)])
def test_backup_exige_administrador_e_aplicativo_encerrado(
    tmp_path,
    monkeypatch,
    administrador,
    encerrado,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)

    with pytest.raises((coordenador.AutorizacaoCoordenadorError, ExclusividadeAtualizacaoError)):
        avancar_backup_pre_atualizacao(
            preparacao.operacao_id,
            contexto,
            verificar_administrador=lambda: administrador,
            verificar_aplicativo_encerrado=lambda: encerrado,
            backend_mutex=BackendMutexMemoria(),
            verificar_acl_administrativa=_acl_valida,
        )

    assert not (preparacao.diario.parent / "backup").exists()


def test_resultado_orfao_impede_nova_copia_e_e_restritivo(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)
    diretorio = preparacao.diario.parent / "backup"
    diretorio.mkdir()
    parcial = diretorio / ".backup-parcial.tmp"
    parcial.write_bytes(b"parcial")

    with pytest.raises(BackupPreAtualizacaoError, match="tentativa"):
        _avancar_backup(preparacao.operacao_id, contexto)

    assert parcial.read_bytes() == b"parcial"
    assert not (diretorio / "pre-update.sqlite3").exists()
    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"


@pytest.mark.parametrize("diretorio_recusado", ["staging", "backup"])
def test_acl_indemonstravel_no_staging_ou_backup_impede_copia(
    tmp_path,
    monkeypatch,
    diretorio_recusado,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)

    def verificar_acl(caminho, grupo):
        resultado = _acl_valida()
        if caminho.name == diretorio_recusado:
            resultado["owner_sid"] = SID_OPERADORES_TESTE
        return resultado

    with pytest.raises(StagingAtualizacaoError):
        avancar_backup_pre_atualizacao(
            preparacao.operacao_id,
            contexto,
            verificar_administrador=lambda: True,
            verificar_aplicativo_encerrado=lambda: True,
            backend_mutex=BackendMutexMemoria(),
            verificar_acl_administrativa=verificar_acl,
        )

    caminho_backup = preparacao.diario.parent / "backup" / "pre-update.sqlite3"
    assert not caminho_backup.exists()


def test_banco_ausente_restringe_sem_criar_backup(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)
    contexto.caminhos.banco.unlink()

    with pytest.raises(BackupPreAtualizacaoError):
        _avancar_backup(preparacao.operacao_id, contexto)

    assert not (preparacao.diario.parent / "backup").exists()
    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"


def test_banco_com_hard_link_e_recusado_sem_modificar_arquivos(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)
    atalho = contexto.caminhos.dados / "atalho-externo.db"
    os.link(contexto.caminhos.banco, atalho)
    hash_antes = _hash(contexto.caminhos.banco)

    with pytest.raises(BackupPreAtualizacaoError, match="redirecionamento"):
        _avancar_backup(preparacao.operacao_id, contexto)

    assert _hash(contexto.caminhos.banco) == hash_antes
    assert _hash(atalho) == hash_antes
    assert not (preparacao.diario.parent / "backup").exists()


def test_falha_do_validador_nao_publica_copia_como_backup(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)

    def criar_com_validacao_recusada(origem, destino, *, validador):
        def recusar(_):
            raise BackupPreAtualizacaoError("validação simulada")

        return coordenador.criar_copia_sqlite_consistente(
            origem,
            destino,
            validador=recusar,
        )

    with pytest.raises(BackupPreAtualizacaoError):
        _avancar_backup(
            preparacao.operacao_id,
            contexto,
            criar_copia=criar_com_validacao_recusada,
        )

    diretorio = preparacao.diario.parent / "backup"
    assert diretorio.is_dir()
    assert not (diretorio / "pre-update.sqlite3").exists()
    assert not (diretorio / "backup-evidence.json").exists()


def test_uuid_incorreto_preserva_identidade_da_operacao_valida(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)
    inexistente = str(uuid4())
    eventos = preparacao.diario.parent / "events"
    hashes_antes = {
        caminho.name: _hash(caminho) for caminho in sorted(eventos.iterdir())
    }

    with pytest.raises(StagingAtualizacaoError, match="válida"):
        _avancar_backup(inexistente, contexto)

    manutencao = _estado_manutencao(contexto)
    assert manutencao["status"] == "UPDATE_RESTRICTED"
    assert manutencao["operation_id"] == preparacao.operacao_id
    assert manutencao["coordinator_state"] == "PACKAGE_VALIDATED"
    assert manutencao["block_reason"] == "EXISTING_OPERATION_REQUIRES_REVIEW"
    assert inexistente not in contexto.caminhos.estado_manutencao.read_text(encoding="utf-8")
    assert {
        caminho.name: _hash(caminho) for caminho in sorted(eventos.iterdir())
    } == hashes_antes
    assert not (preparacao.diario.parent / "backup").exists()


@pytest.mark.parametrize("abandonado", [False, True])
def test_mutex_indisponivel_ou_abandonado_nao_cria_backup(
    tmp_path,
    monkeypatch,
    abandonado,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)
    backend = BackendMutexMemoria(falhar=not abandonado, abandonado=abandonado)

    with pytest.raises(ExclusividadeAtualizacaoError):
        _avancar_backup(
            preparacao.operacao_id,
            contexto,
            backend=backend,
        )

    assert not (preparacao.diario.parent / "backup").exists()


def test_operacao_inexistente_ou_ambigua_bloqueia_sem_novo_backup(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)
    outra = preparacao.diario.parent.parent / str(uuid4())
    outra.mkdir()

    with pytest.raises(BackupPreAtualizacaoError, match="ambíguo"):
        _avancar_backup(str(uuid4()), contexto)

    assert not (preparacao.diario.parent / "backup").exists()
    manutencao = _estado_manutencao(contexto)
    assert manutencao["status"] == "UPDATE_RESTRICTED"
    assert "operation_id" not in manutencao


@pytest.mark.parametrize("etapa", ["BEFORE_BACKUP", "BACKUP_PUBLISHED"])
def test_interrupcao_preserva_evidencias_e_impede_repeticao(
    tmp_path,
    monkeypatch,
    etapa,
):
    contexto, _, preparacao = _preparar_operacao_backup(tmp_path, monkeypatch)

    def interromper(atual):
        if atual == etapa:
            raise SystemExit("interrupção simulada")

    with pytest.raises(SystemExit):
        _avancar_backup(
            preparacao.operacao_id,
            contexto,
            gancho=interromper,
        )

    diretorio = preparacao.diario.parent / "backup"
    assert diretorio.is_dir()
    if etapa == "BACKUP_PUBLISHED":
        assert (diretorio / "pre-update.sqlite3").is_file()
    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"
    conteudo_antes = {
        caminho.name: _hash(caminho)
        for caminho in diretorio.iterdir()
        if caminho.is_file()
    }
    with pytest.raises(BackupPreAtualizacaoError):
        _avancar_backup(preparacao.operacao_id, contexto)
    assert {
        caminho.name: _hash(caminho)
        for caminho in diretorio.iterdir()
        if caminho.is_file()
    } == conteudo_antes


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


def test_publicacao_estado_repete_somente_permissionerror_transitorio_windows(
    tmp_path,
    monkeypatch,
):
    destino = tmp_path / "state.json"
    destino.write_text('{"anterior":true}\n', encoding="utf-8")
    substituir_original = os.replace
    chamadas = 0

    def substituir_com_falha_transitoria(origem, alvo):
        nonlocal chamadas
        chamadas += 1
        if chamadas == 1:
            raise PermissionError("compartilhamento transitorio")
        substituir_original(origem, alvo)

    monkeypatch.setattr(coordenador.os, "replace", substituir_com_falha_transitoria)
    monkeypatch.setattr(coordenador.sys, "platform", "win32")

    coordenador._substituir_json(destino, {"atual": True})

    assert chamadas == 2
    assert json.loads(destino.read_text(encoding="utf-8")) == {"atual": True}


def test_migracao_coordenada_sem_ddl_exige_autorizacao_e_publica_evidencia(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao, backup = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
    )
    banco_antes = _hash(contexto.caminhos.banco)

    resultado = _avancar_migracao(preparacao.operacao_id, contexto)

    assert resultado.estado is EstadoAtualizacao.MIGRATION_COMPLETED
    assert resultado.versao_origem == resultado.versao_destino == VERSAO_ESQUEMA
    assert resultado.migracoes_aplicadas == ()
    assert _hash(contexto.caminhos.banco) == banco_antes
    assert _hash(backup.backup) == backup.sha256
    evidencia = inspecionar_evidencia_migracao_coordenada(
        contexto,
        preparacao.operacao_id,
    )
    assert evidencia.migracoes_aplicadas == ()
    assert evidencia.backup_sha256 == backup.sha256
    assert _estado_manutencao(contexto)["status"] == "MIGRATION_COMPLETED"


def test_noop_recusa_politica_assinada_mas_desconhecida(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao, _ = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
        politica_atualizacao="T60-SEM-MIGRACAO-DESCONHECIDA",
    )

    with pytest.raises(MigracaoCoordenadaError, match="explicitamente"):
        _avancar_migracao(preparacao.operacao_id, contexto)

    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"
    assert not (preparacao.diario.parent / "migration").exists()


def test_inspecao_recusa_tentativa_ausente_com_banco_final_valido(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao, _ = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
    )
    resultado = _avancar_migracao(preparacao.operacao_id, contexto)
    tentativa = resultado.evidencia.parent / "migration-attempt.json"
    tentativa.unlink()

    with pytest.raises(MigracaoCoordenadaError, match="tentativa documentada"):
        inspecionar_evidencia_migracao_coordenada(
            contexto,
            preparacao.operacao_id,
        )

    with sqlite3.connect(contexto.caminhos.banco) as conexao:
        assert conexao.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert resultado.evidencia.is_file()


@pytest.mark.parametrize(
    "alterar",
    [
        lambda documento: documento.update({"package_id": "pacote-divergente"}),
        lambda documento: documento.update({"schema_version_target": 9}),
        lambda documento: documento.update({"backup_sha256": "0" * 64}),
        lambda documento: documento.update(
            {"update_policy_id": "T60-SEM-MIGRACAO-DESCONHECIDA"}
        ),
        lambda documento: documento.update(
            {"homologation_reference": "HOMOLOG-DIVERGENTE"}
        ),
        lambda documento: documento.update(
            {"migration_ids_planned": ["migracao-inventada"]}
        ),
    ],
)
def test_inspecao_recusa_tentativa_adulterada_com_banco_final_valido(
    tmp_path,
    monkeypatch,
    alterar,
):
    contexto, _, preparacao, _ = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
    )
    resultado = _avancar_migracao(preparacao.operacao_id, contexto)
    tentativa = resultado.evidencia.parent / "migration-attempt.json"
    documento = json.loads(tentativa.read_text(encoding="utf-8"))
    alterar(documento)
    tentativa.write_bytes(serializar_json_canonico(documento) + b"\n")

    with pytest.raises(MigracaoCoordenadaError, match="tentativa documentada"):
        inspecionar_evidencia_migracao_coordenada(
            contexto,
            preparacao.operacao_id,
        )

    with sqlite3.connect(contexto.caminhos.banco) as conexao:
        assert conexao.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert resultado.evidencia.is_file()


def test_inspecao_recusa_tentativa_corrompida_com_banco_final_valido(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao, _ = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
    )
    resultado = _avancar_migracao(preparacao.operacao_id, contexto)
    tentativa = resultado.evidencia.parent / "migration-attempt.json"
    tentativa.write_bytes(b"{corrompido\n")

    with pytest.raises(MigracaoCoordenadaError, match="tentativa documentada"):
        inspecionar_evidencia_migracao_coordenada(
            contexto,
            preparacao.operacao_id,
        )

    assert resultado.evidencia.is_file()


def test_inspecao_reautentica_pacote_vinculado_a_cadeia_documental(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao, _ = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
    )
    _avancar_migracao(preparacao.operacao_id, contexto)
    staging = preparacao.diario.parent / "staging"
    (staging / "Sistema-PDV" / "Sistema-PDV.exe").write_bytes(b"adulterado")

    with pytest.raises(MigracaoCoordenadaError, match="autenticado novamente"):
        inspecionar_evidencia_migracao_coordenada(
            contexto,
            preparacao.operacao_id,
        )


def test_inspecao_aceita_cadeia_publicada_antes_de_interrupcao(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao, _ = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
    )

    def interromper(etapa):
        if etapa == "EVIDENCE_PUBLISHED":
            raise SystemExit("interrupcao apos evidencia")

    with pytest.raises(SystemExit):
        _avancar_migracao(
            preparacao.operacao_id,
            contexto,
            gancho=interromper,
        )

    evidencia = inspecionar_evidencia_migracao_coordenada(
        contexto,
        preparacao.operacao_id,
    )
    assert evidencia.migracoes_aplicadas == ()
    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"


def test_migracao_autorizada_reutiliza_fixture_historica_real_t58(
    tmp_path,
    monkeypatch,
):
    identificador = "legado_0010_categorias"
    contexto, _, preparacao, backup = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
        versao_origem=9,
        migracoes=(identificador,),
    )
    _homologar_migracao_historica(monkeypatch)

    resultado = _avancar_migracao(preparacao.operacao_id, contexto)

    assert resultado.versao_origem == 9
    assert resultado.versao_destino == VERSAO_ESQUEMA
    assert resultado.migracoes_aplicadas == (identificador,)
    conexao = sqlite3.connect(contexto.caminhos.banco)
    try:
        assert conexao.execute("PRAGMA user_version").fetchone()[0] == VERSAO_ESQUEMA
    finally:
        conexao.close()
    assert inspecionar_evidencia_migracao_coordenada(
        contexto,
        preparacao.operacao_id,
    ).backup_sha256 == backup.sha256


def test_rota_historica_nao_homologada_continua_recusada(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao, _ = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
        versao_origem=9,
        migracoes=("legado_0010_categorias",),
    )

    with pytest.raises(MigracaoCoordenadaError, match="homologada"):
        _avancar_migracao(preparacao.operacao_id, contexto)

    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"
    with sqlite3.connect(contexto.caminhos.banco) as conexao:
        assert conexao.execute("PRAGMA user_version").fetchone()[0] == 9


@pytest.mark.parametrize("versao_destino", [9, VERSAO_ESQUEMA + 1])
def test_downgrade_ou_destino_desconhecido_e_recusado(
    tmp_path,
    monkeypatch,
    versao_destino,
):
    contexto, _, preparacao, _ = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
        versao_destino=versao_destino,
        migracoes=("rota-inexistente",),
    )

    with pytest.raises(MigracaoCoordenadaError, match="T58 instalado"):
        _avancar_migracao(preparacao.operacao_id, contexto)

    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"


@pytest.mark.parametrize("falha", ["ausente", "corrompido", "evidencia"])
def test_backup_invalido_impede_migracao_e_restringe(
    tmp_path,
    monkeypatch,
    falha,
):
    contexto, _, preparacao, backup = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
    )
    if falha == "ausente":
        backup.backup.unlink()
    elif falha == "corrompido":
        backup.backup.write_bytes(b"nao e sqlite")
    else:
        documento = json.loads(backup.evidencia.read_text(encoding="utf-8"))
        documento["sha256"] = "0" * 64
        backup.evidencia.write_bytes(serializar_json_canonico(documento) + b"\n")

    with pytest.raises(CoordenadorAtualizacaoError):
        _avancar_migracao(preparacao.operacao_id, contexto)

    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"
    assert not (preparacao.diario.parent / "migration").exists()


def test_pacote_alterado_apos_backup_impede_migracao(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao, _ = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
    )
    staging = preparacao.diario.parent / "staging"
    (staging / "Sistema-PDV" / "Sistema-PDV.exe").write_bytes(b"alterado")

    with pytest.raises(PacoteAtualizacaoRecusadoError):
        _avancar_migracao(preparacao.operacao_id, contexto)

    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"


def test_schema_inicial_incompativel_impede_migracao(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao, _ = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
    )
    conexao = sqlite3.connect(contexto.caminhos.banco)
    try:
        conexao.execute("DROP TABLE categorias")
        conexao.commit()
    finally:
        conexao.close()

    with pytest.raises(MigracaoCoordenadaError):
        _avancar_migracao(preparacao.operacao_id, contexto)

    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"


def test_falha_t58_antes_do_commit_preserva_fixture_e_nao_repete(
    tmp_path,
    monkeypatch,
):
    identificador = "legado_0010_categorias"
    contexto, _, preparacao, _ = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
        versao_origem=9,
        migracoes=(identificador,),
    )
    homologadas = list(_homologar_migracao_historica(monkeypatch))
    original = homologadas[-1]

    def aplicar_e_falhar(conexao):
        original.aplicar(conexao)
        raise RuntimeError("falha antes do commit")

    homologadas[-1] = MigracaoVersionada(
        original.origem,
        original.destino,
        original.identificador,
        aplicar_e_falhar,
        False,
        DeclaracaoCompatibilidade.COMPATIVEL,
        original.homologacao,
    )
    monkeypatch.setattr(migracoes_service, "MIGRACOES", tuple(homologadas))

    with pytest.raises(MigracaoCoordenadaError):
        _avancar_migracao(preparacao.operacao_id, contexto)

    conexao = sqlite3.connect(contexto.caminhos.banco)
    try:
        assert conexao.execute("PRAGMA user_version").fetchone()[0] == 9
        assert "categorias" not in {
            linha[0]
            for linha in conexao.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    finally:
        conexao.close()
    falha = json.loads(
        (preparacao.diario.parent / "migration" / "migration-failure.json")
        .read_text(encoding="utf-8")
    )
    assert falha["database_may_have_changed"] is True
    with pytest.raises(MigracaoCoordenadaError):
        _avancar_migracao(preparacao.operacao_id, contexto)


def test_falha_apos_commit_mantem_banco_modificado_em_restricao(
    tmp_path,
    monkeypatch,
):
    identificador = "legado_0010_categorias"
    contexto, _, preparacao, _ = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
        versao_origem=9,
        migracoes=(identificador,),
    )
    _homologar_migracao_historica(monkeypatch)
    executar_original = coordenador.executar_migracoes

    def executar_e_falhar(*args, **kwargs):
        executar_original(*args, **kwargs)
        raise RuntimeError("falha apos commit")

    monkeypatch.setattr(coordenador, "executar_migracoes", executar_e_falhar)

    with pytest.raises(MigracaoCoordenadaError):
        _avancar_migracao(preparacao.operacao_id, contexto)

    conexao = sqlite3.connect(contexto.caminhos.banco)
    try:
        assert conexao.execute("PRAGMA user_version").fetchone()[0] == VERSAO_ESQUEMA
    finally:
        conexao.close()
    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"
    assert (preparacao.diario.parent / "backup" / "pre-update.sqlite3").is_file()


def test_schema_final_incompativel_e_detectado_apos_commit(
    tmp_path,
    monkeypatch,
):
    identificador = "legado_0010_categorias"
    contexto, _, preparacao, _ = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
        versao_origem=9,
        migracoes=(identificador,),
    )
    _homologar_migracao_historica(monkeypatch)
    executar_original = coordenador.executar_migracoes

    def executar_e_adulterar(*args, **kwargs):
        resultado = executar_original(*args, **kwargs)
        conexao = sqlite3.connect(contexto.caminhos.banco)
        try:
            conexao.execute("DROP INDEX ix_produtos_categoria_ativo_nome")
            conexao.commit()
        finally:
            conexao.close()
        return resultado

    monkeypatch.setattr(coordenador, "executar_migracoes", executar_e_adulterar)

    with pytest.raises(MigracaoCoordenadaError, match="banco final"):
        _avancar_migracao(preparacao.operacao_id, contexto)

    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"
    assert not (
        preparacao.diario.parent / "migration" / "migration-evidence.json"
    ).exists()


def test_interrupcao_durante_ddl_reverte_transacao_e_restringe(
    tmp_path,
    monkeypatch,
):
    identificador = "legado_0010_categorias"
    contexto, _, preparacao, _ = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
        versao_origem=9,
        migracoes=(identificador,),
    )
    homologadas = list(_homologar_migracao_historica(monkeypatch))
    original = homologadas[-1]

    def aplicar_e_interromper(conexao):
        original.aplicar(conexao)
        raise SystemExit("interrupcao durante DDL")

    homologadas[-1] = MigracaoVersionada(
        original.origem,
        original.destino,
        original.identificador,
        aplicar_e_interromper,
        False,
        DeclaracaoCompatibilidade.COMPATIVEL,
        original.homologacao,
    )
    monkeypatch.setattr(migracoes_service, "MIGRACOES", tuple(homologadas))

    with pytest.raises(SystemExit):
        _avancar_migracao(preparacao.operacao_id, contexto)

    conexao = sqlite3.connect(contexto.caminhos.banco)
    try:
        assert conexao.execute("PRAGMA user_version").fetchone()[0] == 9
    finally:
        conexao.close()
    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"


@pytest.mark.parametrize(
    "etapa",
    ["ATTEMPT_RECORDED", "BEFORE_MIGRATION", "MIGRATION_EXECUTED"],
)
def test_interrupcao_na_migracao_preserva_evidencias_e_restringe(
    tmp_path,
    monkeypatch,
    etapa,
):
    identificador = "legado_0010_categorias"
    contexto, _, preparacao, backup = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
        versao_origem=9,
        migracoes=(identificador,),
    )
    _homologar_migracao_historica(monkeypatch)

    def interromper(atual):
        if atual == etapa:
            raise SystemExit("interrupcao simulada")

    with pytest.raises(SystemExit):
        _avancar_migracao(
            preparacao.operacao_id,
            contexto,
            gancho=interromper,
        )

    assert _hash(backup.backup) == backup.sha256
    assert (preparacao.diario.parent / "migration" / "migration-attempt.json").is_file()
    assert (preparacao.diario.parent / "migration" / "migration-failure.json").is_file()
    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"


def test_migracao_nao_altera_executavel_configuracao_ou_backups(
    tmp_path,
    monkeypatch,
):
    contexto, _, preparacao, backup = _preparar_operacao_migracao(
        tmp_path,
        monkeypatch,
    )
    backup_existente = (
        contexto.caminhos.raiz_ambiente / "backups" / "existente.backup-test"
    )
    configuracao = contexto.caminhos.configuracao / "pdv.json"
    antes = {
        "executavel": _hash(contexto.caminho_executavel),
        "configuracao": _hash(configuracao),
        "backup_existente": _hash(backup_existente),
        "backup_operacao": _hash(backup.backup),
        "evidencia_backup": _hash(backup.evidencia),
    }

    _avancar_migracao(preparacao.operacao_id, contexto)

    assert _hash(contexto.caminho_executavel) == antes["executavel"]
    assert _hash(configuracao) == antes["configuracao"]
    assert _hash(backup_existente) == antes["backup_existente"]
    assert _hash(backup.backup) == antes["backup_operacao"]
    assert _hash(backup.evidencia) == antes["evidencia_backup"]
