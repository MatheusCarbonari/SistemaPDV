"""Ensaio isolado da recuperação B3 com Win32 e reabertura em outro processo."""

from base64 import b64decode, b64encode
import ctypes
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
from uuid import uuid4

import pytest

from services import checkpoint_confianca_grafica_service as codec
from services import confianca_grafica_service as grafica
from services import importacao_checkpoint_grafico_service as b2
from services import recuperacao_local_checkpoint_grafico_service as b3
from services.contexto_instalacao_service import AmbienteInstalacao, CaminhosInstalacao, ContextoInstalacao
from services.recuperacao_checkpoint_grafico_service import inspecionar_recuperacao
from tests.test_checkpoint_confianca_grafica_service import documentos as fixture_documentos
from tests.test_checkpoint_confianca_grafica_service import snapshot
from tests.test_checkpoint_grafico_ntfs import SAIDA_INTERRUPCAO, _exigir_ntfs_local
from tests.test_confianca_grafica_service import vetor as fixture_vetor
from tests.test_coordenador_atualizacao_service import _acl_valida
from tests.test_importacao_checkpoint_grafico_service import sessao as fixture_sessao

documentos = fixture_documentos
sessao = fixture_sessao
vetor = fixture_vetor

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Ensaio de recuperação em Windows.")
CORTES = [
    ("temporario_sincronizado", "pending"),
    ("confirmado_sem_barreira", "confirmed"),
    ("confirmado_com_barreira", "confirmed"),
    ("confirmado_relido", "confirmed"),
    ("concluido", "confirmed"),
]


def _contexto(dados):
    valores = dados["contexto"]
    return ContextoInstalacao(**{
        **valores,
        "ambiente": AmbienteInstalacao(valores["ambiente"]),
        "caminho_executavel": Path(valores["caminho_executavel"]),
        "raiz_instalacao": Path(valores["raiz_instalacao"]),
        "caminhos": CaminhosInstalacao(**{
            campo: Path(caminho) for campo, caminho in valores["caminhos"].items()
        }),
    })


def _worker_b3():
    ponto = sys.argv[1]
    dados = json.load(sys.stdin)
    contexto = _contexto(dados)
    provisionado = codec.ContextoLeituraCheckpoint(
        codec.IdentidadeCheckpoint(**dados["identidade"]),
        b64decode(dados["raiz"]), dados["key_id"], b64decode(dados["segredo"]),
    )

    def obter_provisionado():
        return provisionado

    def adquirir_mutex(contexto):
        # Mutex Win32 real, com nome exclusivo para não disputar o da instalação comercial.
        return b2.adquirir_manutencao_exclusiva(replace(contexto, ambiente_id=dados["ambiente_mutex"]))

    gravar = b2._gravar_temporario
    substituir = b2.substituir_seletor_windows
    sincronizar = b2.sincronizar_volume_windows
    publicar = b2._publicar
    barreiras = 0

    def gravar_com_corte(caminho, conteudo):
        assinatura = gravar(caminho, conteudo)
        if ponto == "temporario_sincronizado":
            os._exit(SAIDA_INTERRUPCAO)
        return assinatura

    def substituir_com_corte(temporario, destino):
        substituir(temporario, destino)
        if ponto == "confirmado_sem_barreira":
            os._exit(SAIDA_INTERRUPCAO)

    def sincronizar_com_corte(diretorio):
        nonlocal barreiras
        sincronizar(diretorio)
        barreiras += 1
        if ponto == "confirmado_com_barreira" and barreiras == 2:
            os._exit(SAIDA_INTERRUPCAO)

    def publicar_com_corte(*args):
        resultado = publicar(*args)
        if ponto == "confirmado_relido":
            os._exit(SAIDA_INTERRUPCAO)
        return resultado

    # Substitui somente o vínculo com o host instalado e a fonte das DACLs.
    # A elevação, o mutex, o horário Windows, os arquivos e as barreiras são reais.
    with (
        patch.object(b3, "_validar_host_supervisor"),
        patch.object(b3, "adquirir_manutencao_exclusiva", adquirir_mutex),
        patch.object(b3.coordenador, "_ler_acls_windows",
                     lambda caminhos, grupo: [_acl_valida() for _ in caminhos]),
        patch.object(b2, "_gravar_temporario", gravar_com_corte),
        patch.object(b2, "substituir_seletor_windows", substituir_com_corte),
        patch.object(b2, "sincronizar_volume_windows", sincronizar_com_corte),
        patch.object(b2, "_publicar", publicar_com_corte),
    ):
        observacao = b3.inspecionar_checkpoint_local(
            contexto, obter_contexto_provisionado=obter_provisionado,
        )
        if ponto != "inspecionar":
            recibo = b3.recuperar_checkpoint_local(
                contexto, observacao, obter_contexto_provisionado=obter_provisionado,
            )
            print(json.dumps({"recibo": asdict(recibo), "barreiras": barreiras}))
            return

        destino = contexto.caminhos.administrativo / b2.NOME_DIRETORIO / b2.NOME_CHECKPOINT
        pendente_original = b64decode(dados["pendente"])
        documento = observacao.documento
        if documento.estado is codec.EstadoCheckpoint.CONFIRMADO:
            anterior = b3.ObservacaoCheckpointLocal(
                inspecionar_recuperacao(pendente_original, provisionado),
                tuple(dados["identidade_fisica"]),
            )
            try:
                b3.recuperar_checkpoint_local(
                    contexto, anterior, obter_contexto_provisionado=obter_provisionado,
                )
            except b2.ImportacaoCheckpointError as erro:
                if "Nenhum recibo foi emitido" not in str(erro):
                    raise
            else:
                raise AssertionError("Reabertura emitiu recibo histórico.")
            fronteira = documento.confirmado
        elif documento.estado is codec.EstadoCheckpoint.PENDENTE:
            assert destino.read_bytes() == pendente_original
            fronteira = documento.candidato
        else:
            raise AssertionError("Checkpoint incompatível após a reabertura.")
        assert b3.inspecionar_checkpoint_local(
            contexto, obter_contexto_provisionado=obter_provisionado,
        ) == observacao
        print(json.dumps({
            "estado": documento.estado.value,
            "sequence": fronteira.sequence,
            "record_sha256": fronteira.record_sha256,
            "history_sha256": fronteira.history_sha256,
        }))


def _rodar_filho_b3(ponto, dados):
    return subprocess.run(
        [sys.executable, "-B", "-c",
         "from tests.test_recuperacao_local_checkpoint_grafico_ntfs import _worker_b3; _worker_b3()",
         ponto],
        input=json.dumps(dados, default=str), capture_output=True, text=True, timeout=45,
    )


@pytest.mark.parametrize(("ponto", "esperado"), CORTES)
def test_recuperacao_local_barreira_real_ntfs_e_processo_separado(sessao, vetor, ponto, esperado):
    if not ctypes.windll.shell32.IsUserAnAdmin():
        pytest.skip("As barreiras reais do B3 exigem execução elevada específica.")
    _exigir_ntfs_local(sessao.destino.parent)
    agora = datetime.now(timezone.utc).replace(microsecond=0)
    vetor.hora = grafica.HorarioConfiavel(agora, agora)
    vetor.registro.update(
        issued_at_utc=agora.isoformat(),
        expires_at_utc=(agora + timedelta(days=1)).isoformat(),
    )
    anterior = snapshot(vetor, revoked_key_ids=["revogada"])
    candidato = snapshot(vetor, sequence=6, issuers=[], revoked_key_ids=["nova", "revogada"])
    candidato["issuer_identities"] = anterior["issuer_identities"]
    inicial = json.loads(sessao.destino.read_bytes())["payload"]
    operacao = str(uuid4())
    pendente = codec.codificar_checkpoint({
        **inicial, "state": "pending", "confirmed": anterior,
        "pending": {"operation_id": operacao, "candidate": candidato},
    }, sessao.provisionado)

    # Cria a pendência de teste por escrita exclusiva com fsync e confirma a base no volume.
    sessao.destino.unlink()
    fisico = b2._gravar_temporario(sessao.destino, pendente)
    # Usa a função real no processo pai; a fixture simula apenas as primitivas de publicação de b2.
    from services.publicacao_aplicacao_service import sincronizar_volume_windows

    sincronizar_volume_windows(sessao.destino.parent)
    contexto = sessao.provisionado
    fronteira = inspecionar_recuperacao(pendente, contexto).candidato
    dados = {
        "contexto": asdict(sessao.contexto), "ambiente_mutex": str(uuid4()),
        "identidade": asdict(contexto.identidade), "identidade_fisica": fisico,
        "pendente": b64encode(pendente).decode("ascii"),
        "raiz": b64encode(contexto.configuracao_raiz).decode("ascii"),
        "key_id": contexto.hmac_key_id, "segredo": b64encode(contexto.segredo).decode("ascii"),
    }

    execucao = _rodar_filho_b3(ponto, dados)
    if ponto == "concluido":
        assert execucao.returncode == 0, execucao.stderr
        resultado = json.loads(execucao.stdout)
        assert resultado["barreiras"] == 2
        assert resultado["recibo"]["operacao_pendente"] == operacao
        assert resultado["recibo"]["record_sha256"] == fronteira.record_sha256
    else:
        assert execucao.returncode == SAIDA_INTERRUPCAO, execucao.stderr
        assert execucao.stdout == ""

    reabertura = _rodar_filho_b3("inspecionar", dados)
    assert reabertura.returncode == 0, reabertura.stderr
    assert json.loads(reabertura.stdout) == {
        "estado": esperado, "sequence": fronteira.sequence,
        "record_sha256": fronteira.record_sha256, "history_sha256": fronteira.history_sha256,
    }
