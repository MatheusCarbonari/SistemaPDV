"""Contrato estrutural do SQLite, compartilhado sem acessar caminhos da instalação."""

from dataclasses import asdict, dataclass
import hashlib
import json


VERSAO_ESQUEMA = 10


@dataclass(frozen=True, slots=True)
class _ContratoColuna:
    tipo: str
    obrigatoria: bool = False
    chave_primaria: bool = False
    padrao: str | None = None


@dataclass(frozen=True, slots=True)
class _ContratoIndice:
    tabela: str
    colunas: tuple[str, ...]
    unico: bool
    nome: str | None = None
    descendentes: tuple[bool, ...] = ()
    colacoes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _ContratoChaveEstrangeira:
    tabela: str
    coluna: str
    tabela_destino: str
    coluna_destino: str
    ao_excluir: str = "RESTRICT"
    ao_atualizar: str = "NO ACTION"


def impressao_digital_contrato_estrutura(versao: int) -> str:
    """Impressão da projeção estrutural T58, independente de dados e da versão do SQLite."""
    documento = {
        "projecao": 1,
        "versao": versao,
        "tabelas": {
            tabela: {nome: asdict(coluna) for nome, coluna in colunas.items()}
            for tabela, colunas in _contratos_colunas(versao).items()
        },
        "indices": [asdict(indice) for indice in _contratos_indices(versao)],
        "chaves_estrangeiras": [asdict(chave) for chave in _contratos_chaves_estrangeiras(versao)],
    }
    dados = json.dumps(documento, sort_keys=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(dados).hexdigest()


def _contratos_colunas(
    versao: int,
) -> dict[str, dict[str, _ContratoColuna]]:
    pk = _ContratoColuna("INTEGER", chave_primaria=True)
    inteiro = _ContratoColuna("INTEGER")
    inteiro_obrigatorio = _ContratoColuna("INTEGER", obrigatoria=True)
    texto = _ContratoColuna("TEXT")
    texto_obrigatorio = _ContratoColuna("TEXT", obrigatoria=True)
    inteiro_ativo = _ContratoColuna("INTEGER", obrigatoria=True, padrao="1")
    instante_atual = _ContratoColuna(
        "TEXT", obrigatoria=True, padrao="CURRENT_TIMESTAMP"
    )
    produtos = {
        "id": pk,
        "codigo": texto_obrigatorio,
        "nome": texto_obrigatorio,
        "categoria": texto_obrigatorio,
        "forma_venda": texto_obrigatorio,
        "preco_venda_centavos": inteiro_obrigatorio,
        "origem": texto_obrigatorio,
        "ativo": inteiro_ativo,
        "criado_em": instante_atual,
        "atualizado_em": instante_atual,
    }
    if versao >= 10:
        produtos = dict(produtos)
        del produtos["categoria"]
        produtos["categoria_id"] = inteiro_obrigatorio
    vendas = {
        "id": pk,
        "total_centavos": inteiro_obrigatorio,
        "registrada_em": instante_atual,
    }
    if versao >= 4:
        vendas["identificador_tentativa"] = texto
    if versao >= 6:
        vendas.update(
            {
                "motivo_cancelamento": texto,
                "cancelada_em": texto,
                "autorizador_identidade": texto,
                "status": _ContratoColuna(
                    "TEXT", obrigatoria=True, padrao="'ATIVA'"
                ),
            }
        )
    contratos = {"produtos": produtos, "vendas": vendas}
    if versao >= 2:
        contratos["itens_venda"] = {
            "id": pk,
            "venda_id": inteiro_obrigatorio,
            "posicao": inteiro_obrigatorio,
            "produto_id": inteiro,
            "codigo_snapshot": texto,
            "nome_snapshot": texto,
            "forma_venda_snapshot": texto,
            "preco_referencia_centavos": inteiro,
            "tipo_item": texto,
            "origem": texto_obrigatorio,
            "origem_quantidade": texto_obrigatorio,
            "quantidade_decimal": texto,
            "codigo_barras": texto,
            "subtotal_centavos": inteiro_obrigatorio,
        }
    if versao >= 3:
        contratos["pagamentos"] = {
            "id": pk,
            "venda_id": inteiro_obrigatorio,
            "modalidade": texto_obrigatorio,
            "valor_centavos": inteiro_obrigatorio,
        }
    if versao >= 7:
        contratos["historico_precos_produtos"] = {
            "id": pk,
            "produto_id": inteiro_obrigatorio,
            "preco_anterior_centavos": inteiro_obrigatorio,
            "preco_novo_centavos": inteiro_obrigatorio,
            "alterado_em": instante_atual,
        }
    if versao >= 8:
        contratos["usuarios"] = {
            "id": pk,
            "identificacao_acesso": texto_obrigatorio,
            "perfil": texto_obrigatorio,
            "senha_hash": texto_obrigatorio,
            "ativo": inteiro_ativo,
            "criado_em": instante_atual,
        }
        contratos["estado_identidade"] = {
            "id": pk,
            "administrador_inicial_id": inteiro,
            "configurado_em": texto,
        }
    if versao >= 9:
        contratos["codigos_recuperacao"] = {
            "id": pk,
            "usuario_id": inteiro_obrigatorio,
            "conjunto_id": texto_obrigatorio,
            "verificador": texto_obrigatorio,
            "criado_em": instante_atual,
            "consumido_em": texto,
            "revogado_em": texto,
        }
    if versao >= 10:
        contratos["categorias"] = {
            "id": pk,
            "nome": texto_obrigatorio,
            "nome_chave": texto_obrigatorio,
            "ativo": inteiro_ativo,
        }
    return contratos


def _contratos_indices(versao: int) -> tuple[_ContratoIndice, ...]:
    contratos = [
        _ContratoIndice(
            "produtos", ("codigo",), True,
            descendentes=(False,), colacoes=("BINARY",),
        ),
    ]
    if versao >= 2:
        contratos.append(
            _ContratoIndice(
                "itens_venda",
                ("venda_id", "posicao"),
                True,
                descendentes=(False, False),
                colacoes=("BINARY", "BINARY"),
            )
        )
    if versao >= 4:
        contratos.append(
            _ContratoIndice(
                "vendas",
                ("identificador_tentativa",),
                True,
                "ux_vendas_identificador_tentativa",
                (False,),
                ("BINARY",),
            )
        )
    if versao >= 5:
        contratos.append(
            _ContratoIndice(
                "vendas",
                ("registrada_em", "id"),
                False,
                "ix_vendas_registrada_em_id",
                (True, True),
                ("BINARY", "BINARY"),
            )
        )
    if versao >= 7:
        contratos.append(
            _ContratoIndice(
                "historico_precos_produtos",
                ("produto_id", "alterado_em", "id"),
                False,
                "ix_historico_precos_produto_data",
                (False, True, True),
                ("BINARY", "BINARY", "BINARY"),
            )
        )
    if versao >= 8:
        contratos.extend(
            (
                _ContratoIndice(
                    "usuarios",
                    ("identificacao_acesso",),
                    True,
                    descendentes=(False,),
                    colacoes=("NOCASE",),
                ),
                _ContratoIndice(
                    "estado_identidade",
                    ("administrador_inicial_id",),
                    True,
                    descendentes=(False,),
                    colacoes=("BINARY",),
                ),
            )
        )
    if versao >= 9:
        contratos.extend(
            (
                _ContratoIndice(
                    "codigos_recuperacao",
                    ("verificador",),
                    True,
                    descendentes=(False,),
                    colacoes=("BINARY",),
                ),
                _ContratoIndice(
                    "codigos_recuperacao",
                    ("usuario_id", "conjunto_id", "id"),
                    False,
                    "ix_codigos_recuperacao_usuario_conjunto",
                    (False, False, False),
                    ("BINARY", "BINARY", "BINARY"),
                ),
            )
        )
    if versao >= 10:
        contratos.extend(
            (
                _ContratoIndice(
                    "categorias",
                    ("nome_chave",),
                    True,
                    descendentes=(False,),
                    colacoes=("BINARY",),
                ),
                _ContratoIndice(
                    "produtos",
                    ("categoria_id", "ativo", "nome"),
                    False,
                    "ix_produtos_categoria_ativo_nome",
                    (False, False, False),
                    ("BINARY", "BINARY", "BINARY"),
                ),
            )
        )
    return tuple(contratos)


def _contratos_chaves_estrangeiras(
    versao: int,
) -> tuple[_ContratoChaveEstrangeira, ...]:
    contratos: list[_ContratoChaveEstrangeira] = []
    if versao >= 2:
        contratos.extend(
            (
                _ContratoChaveEstrangeira(
                    "itens_venda", "venda_id", "vendas", "id"
                ),
                _ContratoChaveEstrangeira(
                    "itens_venda", "produto_id", "produtos", "id"
                ),
            )
        )
    if versao >= 3:
        contratos.append(
            _ContratoChaveEstrangeira(
                "pagamentos", "venda_id", "vendas", "id"
            )
        )
    if versao >= 7:
        contratos.append(
            _ContratoChaveEstrangeira(
                "historico_precos_produtos", "produto_id", "produtos", "id"
            )
        )
    if versao >= 8:
        contratos.append(
            _ContratoChaveEstrangeira(
                "estado_identidade",
                "administrador_inicial_id",
                "usuarios",
                "id",
            )
        )
    if versao >= 9:
        contratos.append(
            _ContratoChaveEstrangeira(
                "codigos_recuperacao", "usuario_id", "usuarios", "id"
            )
        )
    if versao >= 10:
        contratos.append(
            _ContratoChaveEstrangeira(
                "produtos", "categoria_id", "categorias", "id"
            )
        )
    return tuple(contratos)
