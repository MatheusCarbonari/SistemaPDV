import json
import sys
from contextlib import nullcontext
from hashlib import sha256
from io import StringIO
from types import SimpleNamespace
from uuid import uuid4

import pytest

import maintenance_host as host
from services import checkpoint_confianca_grafica_service as codec
from services import comandos_checkpoint_grafico_service as comandos
from services import importacao_checkpoint_grafico_service as b2
from services.instancia_unica_service import InstanciaJaExecutandoError
from services.layout_publicavel_service import IntegridadePayloadError
from services.provisionamento_checkpoint_grafico_service import (
    ProvisionamentoCheckpointError,
)
from tests.test_checkpoint_confianca_grafica_service import (
    documentos as fixture_documentos,
)
from tests.test_confianca_grafica_service import vetor as fixture_vetor
from tests.test_importacao_checkpoint_grafico_service import estado_checkpoint
from tests.test_importacao_checkpoint_grafico_service import sessao as fixture_sessao
from tests.test_recuperacao_local_checkpoint_grafico_service import (
    pendencia as fixture_pendencia,
)
from tests.test_recuperacao_local_checkpoint_grafico_service import (
    relogio_local as fixture_relogio,
)
from tools.instalador_windows import gerar_integridade_lancador

documentos = fixture_documentos
vetor = fixture_vetor
sessao = fixture_sessao
pendencia = fixture_pendencia
relogio_local = fixture_relogio


@pytest.fixture
def entrada(pendencia, relogio_local, monkeypatch):
    # Apenas os limites do host e a fonte física B4.1 são substituídos no teste.
    monkeypatch.setattr(host, "administrador_elevado", lambda: True)
    monkeypatch.setattr(comandos, "_exigir_console", lambda: None)
    monkeypatch.setattr(comandos, "resolver_contexto_instalacao", lambda: pendencia.contexto)
    verificar_lancamento = comandos._exigir_lancamento_confiavel
    monkeypatch.setattr(comandos, "_exigir_lancamento_confiavel", lambda contexto: None)
    monkeypatch.setattr(comandos, "obter_contexto_leitura_checkpoint", lambda: pendencia.provisionado)
    dados = pendencia.destino.read_bytes()
    inspe = codec.inspecionar_checkpoint(dados, pendencia.provisionado)
    return SimpleNamespace(
        sessao=pendencia, dados=dados, candidato=inspe.checkpoint.pendente,
        verificar_lancamento=verificar_lancamento,
    )


def _chamar(monkeypatch, comando, *args):
    monkeypatch.setattr(sys, "argv", ["host.exe", comando, *args])
    return host.main()


def _responder(monkeypatch, texto, antes=lambda: None):
    class ConsoleTeste(StringIO):
        def readline(self, tamanho=-1):
            antes()
            return super().readline(tamanho)

    monkeypatch.setattr(sys, "stdin", ConsoleTeste(texto))


def test_inspecao_publica_apenas_campos_publicos_sem_escrita(entrada, monkeypatch, capsys):
    assert _chamar(monkeypatch, host.COMANDO_INSPECAO_GRAFICA) == 0
    output = capsys.readouterr()
    dados = json.loads(output.out)
    assert dados["installation_id"] == entrada.sessao.contexto.instalacao_id
    assert dados["product_id"] == entrada.sessao.contexto.produto_id
    assert dados["environment_id"] == entrada.sessao.contexto.ambiente_id
    assert dados["state"] == "pending"
    assert dados["operation_id"] == entrada.candidato.operation_id
    assert dados["checkpoint_sha256"] == sha256(entrada.dados).hexdigest()
    assert dados["candidate"]["sequence"] == 6
    assert dados["candidate"]["record_sha256"] == entrada.candidato.candidate.historico.sha256
    assert set(dados) == {
        "state", "installation_id", "product_id", "environment_id", "root_config_sha256",
        "checkpoint_sha256", "operation_id", "confirmed", "candidate",
    }
    assert set(dados["candidate"]) == {"sequence", "record_sha256", "history_sha256", "utc_floor"}
    assert output.err == "" and entrada.sessao.eventos == []
    assert entrada.sessao.destino.read_bytes() == entrada.dados


def test_recuperacao_usa_b3_e_emite_somente_recibo_atual(entrada, monkeypatch, capsys):
    _responder(monkeypatch, entrada.candidato.operation_id + "\n")
    assert _chamar(monkeypatch, host.COMANDO_RECUPERACAO_GRAFICA) == 0
    linhas = capsys.readouterr().out.splitlines()
    assert json.loads(linhas[0])["operation_id"] == entrada.candidato.operation_id
    recibo = json.loads(linhas[-1])
    assert recibo["operacao_pendente"] == entrada.candidato.operation_id
    assert recibo["sequence"] == 6
    final = codec.inspecionar_checkpoint(
        entrada.sessao.destino.read_bytes(), entrada.sessao.provisionado,
    ).checkpoint.confirmado
    assert final.historico == entrada.candidato.candidate.historico
    assert entrada.sessao.eventos == [
        ("barreira", "pending"), ("substituição", "confirmed"), ("barreira", "confirmed"),
    ]


@pytest.mark.parametrize("caso", ["eof", "outro_uuid", "espaco", "ctrl_c", "extra_argumento"])
def test_cancelamento_ou_resposta_divergente_nao_publica(entrada, monkeypatch, capsys, caso):
    texto = {
        "eof": "",
        "outro_uuid": str(uuid4()) + "\n",
        "espaco": entrada.candidato.operation_id + " \n",
    }

    def interromper():
        raise KeyboardInterrupt

    _responder(monkeypatch, texto.get(caso, ""), interromper if caso == "ctrl_c" else lambda: None)
    args = (entrada.candidato.operation_id,) if caso == "extra_argumento" else ()
    assert _chamar(monkeypatch, host.COMANDO_RECUPERACAO_GRAFICA, *args) == (2 if args else 5)
    assert "operacao_recuperacao" not in capsys.readouterr().out
    assert entrada.sessao.destino.read_bytes() == entrada.dados
    assert entrada.sessao.eventos == []


@pytest.mark.parametrize("comando", [host.COMANDO_INSPECAO_GRAFICA, host.COMANDO_RECUPERACAO_GRAFICA])
def test_recusa_sem_elevacao(monkeypatch, comando):
    monkeypatch.setattr(host, "administrador_elevado", lambda: False)
    assert _chamar(monkeypatch, comando) == 5


@pytest.mark.skipif(sys.platform != "win32", reason="Exige o verificador de console Win32.")
@pytest.mark.parametrize("entrada_padrao", [None, StringIO("conteúdo redirecionado")])
def test_recusa_console_ausente_ou_entrada_redirecionada(monkeypatch, capsys, entrada_padrao):
    monkeypatch.setattr(host, "administrador_elevado", lambda: True)
    monkeypatch.setattr(sys, "stdin", entrada_padrao)
    monkeypatch.setattr(comandos, "resolver_contexto_instalacao", lambda: pytest.fail("abriu a instalação"))
    assert _chamar(monkeypatch, host.COMANDO_RECUPERACAO_GRAFICA) == 5
    assert "console Windows interativo" in capsys.readouterr().err


@pytest.mark.parametrize("causa", ["lancador", "material"])
def test_cadeia_incompleta_nao_apresenta_checkpoint(entrada, monkeypatch, capsys, causa):
    def recusar(*args):
        raise ProvisionamentoCheckpointError("material indisponível")

    monkeypatch.setattr(comandos, "obter_contexto_leitura_checkpoint", recusar)
    if causa == "lancador":
        monkeypatch.setattr(comandos, "_exigir_lancamento_confiavel", entrada.verificar_lancamento)
        monkeypatch.setattr(comandos, "obter_contexto_leitura_checkpoint",
                            lambda: pytest.fail("leu material antes de comprovar o lançador"))
    assert _chamar(monkeypatch, host.COMANDO_INSPECAO_GRAFICA) == (5 if causa == "lancador" else 1)
    assert capsys.readouterr().out == ""
    assert entrada.sessao.destino.read_bytes() == entrada.dados
    assert entrada.sessao.eventos == []


@pytest.mark.parametrize("mudanca", ["candidato", "fisico", "mutex_ocupado", "mutex_abandonado"])
def test_revalidacao_do_b3_recusa_mudanca_entre_inspecao_e_confirmacao(
    entrada, monkeypatch, capsys, mudanca,
):
    destino = entrada.sessao.destino

    def mudar():
        if mudanca == "candidato":
            doc = json.loads(entrada.dados)["payload"]
            doc["pending"]["operation_id"] = str(uuid4())
            destino.write_bytes(codec.codificar_checkpoint(doc, entrada.sessao.provisionado))
        elif mudanca == "fisico":
            copia = destino.with_name("outro-objeto")
            copia.write_bytes(entrada.dados)
            copia.replace(destino)
        elif mudanca == "mutex_ocupado":
            def recusar(*args, **kwargs):
                raise InstanciaJaExecutandoError("ocupado")

            monkeypatch.setattr(entrada.sessao.mutex, "adquirir", recusar)
        else:
            entrada.sessao.mutex.abandonado = True

    _responder(monkeypatch, entrada.candidato.operation_id + "\n", mudar)
    assert _chamar(monkeypatch, host.COMANDO_RECUPERACAO_GRAFICA) == 1
    output = capsys.readouterr()
    assert "nova inspeção" in output.err and "operacao_recuperacao" not in output.out
    assert estado_checkpoint(destino) == "pending"
    assert entrada.sessao.eventos == []


@pytest.mark.parametrize("ponto", ["pending", "confirmed"])
def test_falha_na_publicacao_orienta_inspecao_e_nao_reconstroi_recibo(
    entrada, monkeypatch, capsys, ponto,
):
    barreira = b2.sincronizar_volume_windows

    def interromper(diretorio):
        barreira(diretorio)
        if estado_checkpoint(entrada.sessao.destino) == ponto:
            raise OSError("barreira interrompida")

    monkeypatch.setattr(b2, "sincronizar_volume_windows", interromper)
    _responder(monkeypatch, entrada.candidato.operation_id + "\n")
    assert _chamar(monkeypatch, host.COMANDO_RECUPERACAO_GRAFICA) == 1
    output = capsys.readouterr()
    assert "nova inspeção" in output.err and "operacao_recuperacao" not in output.out
    assert estado_checkpoint(entrada.sessao.destino) == ponto

    if ponto == "confirmed":
        assert _chamar(monkeypatch, host.COMANDO_RECUPERACAO_GRAFICA) == 5
        output = capsys.readouterr()
        assert json.loads(output.out)["state"] == "confirmed"
        assert "operacao_recuperacao" not in output.out


@pytest.mark.parametrize("caso", ["valido", "caminho", "nascimento", "token", "digest", "runtime", "encerrado"])
def test_guarda_de_lancamento_exige_processo_pai_aprovado(pendencia, monkeypatch, caso):
    contexto = pendencia.contexto
    caminho = contexto.raiz_instalacao / "installer" / comandos.NOME_LANCADOR_GRAFICO
    caminho.parent.mkdir(exist_ok=True)
    caminho.write_bytes(b"artefato inerte exclusivamente de teste")
    runtime = caminho.parent / comandos.NOME_RUNTIME_LANCADOR_GRAFICO
    runtime.mkdir()
    (runtime / "runtime.dll").write_bytes(b"runtime inerte")
    inventario = gerar_integridade_lancador(caminho.parent)
    digest = sha256(inventario.read_bytes()).hexdigest()
    (caminho.parent / "provision_installation.ps1").touch()
    if caso == "runtime":
        (runtime / "runtime.dll").write_bytes(b"runtime adulterado")
    monkeypatch.setattr(comandos, "_LANCADORES_APROVADOS", {
        contexto.ambiente_id: "0" * 64 if caso == "digest" else digest,
    })
    win = SimpleNamespace(
        QUERY_PROCESS=0x1000, TIMEOUT=258, open_process=lambda *args: "pai", handle=nullcontext,
        imagem_processo=lambda _: caminho.with_suffix(".tmp") if caso == "caminho" else caminho,
        nascimento=lambda processo: 3 if processo == "pai" and caso == "nascimento" else
        (1 if processo == "pai" else 2),
        token=lambda processo: {"elevado": processo == "host" or caso != "token", "usuario": "teste"},
        fixar_leitura=nullcontext,
        wait=lambda *args: 0 if caso == "encerrado" else 258,
    )
    monkeypatch.setattr(comandos, "_validar_host_supervisor", lambda _: (win, "host"))
    if caso == "valido":
        comandos._exigir_lancamento_confiavel(contexto)
    else:
        with pytest.raises((comandos._EntradaCheckpointError, IntegridadePayloadError)):
            comandos._exigir_lancamento_confiavel(contexto)
