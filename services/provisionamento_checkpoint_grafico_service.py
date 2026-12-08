"""Provisionamento local do checkpoint gráfico pelo host administrativo instalado."""

import os
import subprocess
from contextlib import contextmanager
from dataclasses import asdict
from hashlib import sha256
from hmac import compare_digest
from secrets import token_bytes
from uuid import uuid4

from services import checkpoint_confianca_grafica_service as codec
from services import confianca_grafica_service as grafica
from services import coordenador_atualizacao_service as coordenador
from services import importacao_checkpoint_grafico_service as b2
from services.contexto_instalacao_service import (
    CHAVE_REGISTRO_INSTALACOES,
    CONTRATO_MANUTENCAO_VERSAO,
    ContextoInstalacaoError,
    _ler_json_administrativo,
    _ler_valor_registro,
    resolver_contexto_instalacao,
    validar_identidade_comercial_para_manutencao,
    verificar_estado_manutencao,
)
from services.diagnostico_publicado_service import (
    DiagnosticoPublicadoError,
    _validar_host_supervisor,
)
from services.evidencia_saude_service import _mover_sem_substituir_windows
from services.instancia_unica_service import (
    InstanciaUnicaError,
    adquirir_manutencao_exclusiva,
)
from services.integridade_host_service import (
    NOME_EXECUTAVEL_HOST,
    NOME_INVENTARIO_HOST,
    validar_integridade_host_instalado,
)
from services.layout_publicavel_service import (
    LayoutPublicavelError,
    _exigir_entrada_regular,
    serializar_json_canonico,
)

# Bytes canônicos de política por ambiente, aprovados na cadeia do build do host.
# A distribuição ainda não recebeu material aprovado para nenhum ambiente.
_RAIZES_APROVADAS: dict[str, bytes] = {}
_ESTADO = "GraphicTrustProvisioningState"
_PROVA_SETUP = "GraphicTrustBootstrapProofSha256"
_MATERIAL = "GraphicTrust"
_AUTORIZADO = "authorized-v1"
_INICIADO = "started-v1"
_PRONTO = "ready-v1"


class ProvisionamentoCheckpointError(RuntimeError):
    """O estado persistente não comprovou o provisionamento gráfico."""


# O subprocesso recebe somente a identidade pública e a operação de ACL.
# A chave nova já nasce com a DACL protegida, antes de qualquer escrita de valores.
_ACL_REGISTRO = r"""
$ErrorActionPreference = 'Stop'
$installation = [Console]::ReadLine()
$operation = [Console]::ReadLine()
$admins = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
$system = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
$sids = @($admins.Value, $system.Value)
function Assert-RegistryAcl($key, [bool]$secret) {
    if ($null -eq $key) { throw 'Registro inexistente.' }
    $acl = $key.GetAccessControl()
    $raw = [Security.AccessControl.RawSecurityDescriptor]::new($acl.GetSecurityDescriptorBinaryForm(), 0)
    if ($null -eq $raw.DiscretionaryAcl -or -not $acl.AreAccessRulesCanonical -or $raw.Owner.Value -notin $sids) {
        throw 'DACL ou proprietário incompatível.'
    }
    if ($secret -and -not $acl.AreAccessRulesProtected) { throw 'DACL desprotegida.' }
    $full = [Security.AccessControl.RegistryRights]::FullControl
    $seen = @()
    foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        $sid = $rule.IdentityReference.Value
        if ($secret) {
            if ($sid -notin $sids -or $rule.IsInherited -or $rule.InheritanceFlags -ne 'None' -or
                $rule.PropagationFlags -ne 'None' -or $rule.AccessControlType -ne 'Allow' -or
                $rule.RegistryRights -ne $full -or $sid -in $seen) { throw 'DACL do segredo incompatível.' }
            $seen += $sid
        } elseif ($rule.AccessControlType -eq 'Allow' -and $sid -notin $sids -and
                  ([int]$rule.RegistryRights -band 0x500D0026) -ne 0) {
            throw 'Escrita não autorizada na âncora.'
        }
    }
    if ($secret -and $seen.Count -ne 2) { throw 'DACL do segredo incompleta.' }
}
$base = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine', 'Registry64')
try {
    $name = 'SOFTWARE\Sistema-PDV\Installations\' + $installation
    foreach ($path in @('SOFTWARE\Sistema-PDV', 'SOFTWARE\Sistema-PDV\Installations', $name)) {
        $key = $base.OpenSubKey($path)
        try { Assert-RegistryAcl $key $false } finally { if ($null -ne $key) { $key.Dispose() } }
    }
    if ($operation -eq 'parent') { return }
    if ($operation -eq 'create') {
        $parent = $base.OpenSubKey($name, $true)
        try {
            $existing = $parent.OpenSubKey('GraphicTrust')
            if ($null -ne $existing) { $existing.Dispose(); throw 'Material já existente.' }
            $security = [Security.AccessControl.RegistrySecurity]::new()
            $security.SetOwner($admins)
            $security.SetAccessRuleProtection($true, $false)
            foreach ($sid in @($admins, $system)) {
                $security.AddAccessRule([Security.AccessControl.RegistryAccessRule]::new($sid, 'FullControl', 'Allow'))
            }
            $key = $parent.CreateSubKey('GraphicTrust', 'ReadWriteSubTree', 'None', $security)
            try { Assert-RegistryAcl $key $true } finally { if ($null -ne $key) { $key.Dispose() } }
        } finally { $parent.Dispose() }
    } else {
        $key = $base.OpenSubKey($name + '\GraphicTrust')
        try { Assert-RegistryAcl $key $true } finally { if ($null -ne $key) { $key.Dispose() } }
    }
} finally { $base.Dispose() }
"""


def _acl_registro(instalacao_id, operacao):
    resultado = subprocess.run(
        [os.fspath(coordenador._powershell_windows_sistema()), "-NoLogo", "-NoProfile",
         "-NonInteractive", "-Command", _ACL_REGISTRO],
        input=f"{instalacao_id}\n{operacao}\n", text=True, capture_output=True, timeout=30, check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if resultado.returncode:
        raise ProvisionamentoCheckpointError("A DACL do provisionamento HKLM64 não foi comprovada.")


class _RegistroGrafico:
    def __init__(self, contexto, *, escrita=False):
        import winreg

        self._winreg = winreg
        self._id = grafica._uuid(contexto.instalacao_id)
        _acl_registro(self._id, "parent")
        self._acesso = winreg.KEY_WOW64_64KEY | winreg.KEY_READ
        if escrita:
            self._acesso |= winreg.KEY_SET_VALUE
        self._chave = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, CHAVE_REGISTRO_INSTALACOES + "\\" + self._id, 0, self._acesso,
        )

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._chave.Close()

    def pin_host(self):
        return _ler_valor_registro(self._chave, "HostIntegritySha256")

    def estado(self):
        try:
            return _ler_valor_registro(self._chave, _ESTADO)
        except FileNotFoundError:
            return None

    def prova_setup_sha256(self):
        return _ler_valor_registro(self._chave, _PROVA_SETUP)

    def marcar(self, estado):
        w = self._winreg
        w.SetValueEx(self._chave, _ESTADO, 0, w.REG_SZ, estado)
        w.FlushKey(self._chave)

    def tem_material(self):
        try:
            with self._winreg.OpenKey(self._chave, _MATERIAL, 0, self._acesso):
                return True
        except FileNotFoundError:
            return False

    def gravar_material(self, material):
        w = self._winreg
        _acl_registro(self._id, "create")
        with w.OpenKey(self._chave, _MATERIAL, 0, self._acesso) as chave:
            w.SetValueEx(chave, "RootConfiguration", 0, w.REG_BINARY, material.configuracao_raiz)
            w.SetValueEx(chave, "HmacKeyId", 0, w.REG_SZ, material.hmac_key_id)
            w.SetValueEx(chave, "HmacSecret", 0, w.REG_BINARY, material.segredo)
            w.FlushKey(chave)

    def ler_material(self, identidade):
        w = self._winreg
        _acl_registro(self._id, "read")
        with w.OpenKey(self._chave, _MATERIAL, 0, self._acesso) as chave:
            raiz, tipo_raiz = w.QueryValueEx(chave, "RootConfiguration")
            key_id = _ler_valor_registro(chave, "HmacKeyId")
            segredo, tipo_segredo = w.QueryValueEx(chave, "HmacSecret")
        if tipo_raiz != w.REG_BINARY or tipo_segredo != w.REG_BINARY:
            raise ProvisionamentoCheckpointError("Material gráfico persistido inválido.")
        return codec.ContextoLeituraCheckpoint(identidade, raiz, key_id, segredo)


def _identidade(contexto):
    return codec.IdentidadeCheckpoint(contexto.instalacao_id, contexto.produto_id, contexto.ambiente_id)


def _configuracao_aprovada(identidade, key_id):
    dados = _RAIZES_APROVADAS.get(identidade.environment_id)
    if dados is None:
        raise ProvisionamentoCheckpointError("Não há política raiz gráfica aprovada para este ambiente.")
    politica = grafica._decodificar(dados, codec.MAX_CONFIGURACAO)
    grafica._campos(
        politica, "schema_version product_id environment_id root_id root_generation "
        "minimum_sequence authorized_profiles keys",
    )
    if (politica["product_id"], politica["environment_id"]) != (
        identidade.product_id, identidade.environment_id,
    ):
        raise ProvisionamentoCheckpointError("A política raiz não pertence ao produto e ambiente.")
    return serializar_json_canonico({
        **politica, "installation_id": identidade.installation_id, "hmac_key_id": key_id,
    }) + b"\n"


def _validar_material(material):
    if material.configuracao_raiz != _configuracao_aprovada(material.identidade, material.hmac_key_id):
        raise ProvisionamentoCheckpointError("A raiz persistida diverge da política aprovada.")
    codec._raiz(material)


@contextmanager
def _falhar_sem_expor_material():
    try:
        yield
    except (OSError, ValueError, TypeError, subprocess.SubprocessError, ContextoInstalacaoError,
            DiagnosticoPublicadoError, InstanciaUnicaError, LayoutPublicavelError,
            coordenador.CoordenadorAtualizacaoError, b2.ImportacaoCheckpointError,
            grafica.ContratoConfiancaGraficaError):
        raise ProvisionamentoCheckpointError(
            "O provisionamento gráfico ou a instalação não pôde ser comprovado."
        ) from None


def _contexto_host():
    contexto = resolver_contexto_instalacao()
    _validar_host_supervisor(contexto)
    return contexto


def _verificar_host_instalado(contexto, registro):
    raiz = contexto.raiz_instalacao
    host = raiz / "maintenance"
    runtime = host / "_internal"
    verificar = coordenador._verificar_acl_administrativa_windows
    coordenador._acls_publicacao(contexto, verificar, raiz, (raiz, host, runtime), protegida=True)
    inventario = host / NOME_INVENTARIO_HOST
    executavel = host / NOME_EXECUTAVEL_HOST
    disco = tuple(coordenador._arvore_publicacao(runtime))
    coordenador._acls_publicacao(contexto, verificar, host, (inventario, executavel, *disco))
    validar_integridade_host_instalado(host, registro.pin_host())
    validar_identidade_comercial_para_manutencao(contexto)


def _ler_pronto(contexto, registro):
    if registro.estado() != _PRONTO:
        raise ProvisionamentoCheckpointError("O provisionamento gráfico está ausente ou incompleto.")
    material = registro.ler_material(_identidade(contexto))
    _validar_material(material)
    destino, ler, _ = b2._abrir_area_checkpoint(contexto, coordenador._verificar_acl_administrativa_windows)
    b2._autenticar(ler(destino)[0], material)
    return material


def obter_contexto_leitura_checkpoint() -> codec.ContextoLeituraCheckpoint:
    """Leitura interna do host. Pode ser usada sob o mutex mantido pelo chamador."""
    with _falhar_sem_expor_material():
        contexto = _contexto_host()
        with _RegistroGrafico(contexto) as registro:
            _verificar_host_instalado(contexto, registro)
            _verificar_arquivo_estado_manutencao(contexto)
            verificar_estado_manutencao(contexto)
            return _ler_pronto(contexto, registro)


def _verificar_arquivo_estado_manutencao(contexto):
    caminhos = contexto.caminhos
    verificar = coordenador._verificar_acl_administrativa_windows
    instalacao = caminhos.estado_manutencao
    coordenador._acls_publicacao(
        contexto, verificar, caminhos.raiz_ambiente, (caminhos.manutencao,), protegida=True,
    )
    coordenador._acls_publicacao(contexto, verificar, caminhos.manutencao, (instalacao,))
    _exigir_entrada_regular(instalacao, diretorio=False)
    return instalacao


def _preparar_diretorio_novo(contexto):
    caminhos = contexto.caminhos
    diretorio = caminhos.administrativo / b2.NOME_DIRETORIO
    for ancestral in reversed(diretorio.parents):
        _exigir_entrada_regular(ancestral, diretorio=True)
    verificar = coordenador._verificar_acl_administrativa_windows
    coordenador._acls_publicacao(
        contexto, verificar, caminhos.raiz_ambiente, (caminhos.administrativo,), protegida=True,
    )
    coordenador._acls_publicacao(
        contexto, verificar, caminhos.administrativo, (caminhos.descritor_identidade,),
    )
    instalacao = _verificar_arquivo_estado_manutencao(contexto)
    estado = _ler_json_administrativo(instalacao, "estado inicial de instalação")
    if (type(estado.get("contract_version")) is not int
            or estado["contract_version"] != CONTRATO_MANUTENCAO_VERSAO
            or estado.get("status") != "INSTALLING"
            or any(estado.get(campo) != valor for campo, valor in asdict(_identidade(contexto)).items())):
        raise ProvisionamentoCheckpointError("O Setup não comprovou uma instalação nova.")
    if os.path.lexists(diretorio):
        raise ProvisionamentoCheckpointError("A área gráfica já existe. Reparo administrativo necessário.")
    return diretorio


def _publicar_inicial(contexto, diretorio, material):
    dados = codec.codificar_checkpoint({
        "schema_version": 1, **asdict(material.identidade),
        "root_config_sha256": sha256(material.configuracao_raiz).hexdigest(),
        "hmac_key_id": material.hmac_key_id,
        "state": "initial", "confirmed": None, "pending": None,
    }, material)
    diretorio.mkdir()
    destino, ler, _ = b2._abrir_area_checkpoint(contexto, coordenador._verificar_acl_administrativa_windows)
    temporario = diretorio / f".{destino.name}.{uuid4().hex}.tmp"
    fisico = b2._gravar_temporario(temporario, dados)
    if ler(temporario) != (dados, fisico):
        raise ProvisionamentoCheckpointError("A cópia inicial do checkpoint diverge.")
    _mover_sem_substituir_windows(temporario, destino)
    b2.sincronizar_volume_windows(diretorio)
    relido = ler(destino)
    if relido != (dados, fisico):
        raise ProvisionamentoCheckpointError("A releitura do checkpoint inicial diverge.")
    b2._autenticar(relido[0], material)


def sondar_provisionamento_setup() -> bool:
    """Confere a instalação nova e informa se o host contém uma política aprovada."""
    with _falhar_sem_expor_material():
        contexto = _contexto_host()
        with _RegistroGrafico(contexto) as registro:
            _verificar_host_instalado(contexto, registro)
            if registro.estado() is not None or registro.tem_material():
                raise ProvisionamentoCheckpointError("Já existe estado de provisionamento gráfico.")
            _preparar_diretorio_novo(contexto)
            return contexto.ambiente_id in _RAIZES_APROVADAS


def provisionar_checkpoint_inicial(*, prova_setup: str | None = None) -> None:
    """Consome a autorização de instalação nova. Nunca reemite uma autorização."""
    with _falhar_sem_expor_material():
        contexto = _contexto_host()
        with adquirir_manutencao_exclusiva(contexto) as exclusivo, _RegistroGrafico(
            contexto, escrita=True,
        ) as registro:
            if exclusivo.mutex_abandonado:
                raise ProvisionamentoCheckpointError("Mutex abandonado. Provisionamento recusado.")
            _verificar_host_instalado(contexto, registro)
            estado = registro.estado()
            if estado == _PRONTO and prova_setup is None:
                _ler_pronto(contexto, registro)
                return
            if estado != _AUTORIZADO or registro.tem_material():
                raise ProvisionamentoCheckpointError("Instalação nova sem autorização de provisionamento.")
            if prova_setup is None or not compare_digest(
                sha256(bytes.fromhex(grafica._texto(prova_setup, grafica._HASH))).hexdigest(),
                grafica._texto(registro.prova_setup_sha256(), grafica._HASH),
            ):
                raise ProvisionamentoCheckpointError("A prova de uso único do Setup é inválida.")
            identidade = _identidade(contexto)
            key_id = str(uuid4())
            raiz = _configuracao_aprovada(identidade, key_id)
            diretorio = _preparar_diretorio_novo(contexto)
            material = codec.ContextoLeituraCheckpoint(identidade, raiz, key_id, token_bytes(32))
            _validar_material(material)
            registro.marcar(_INICIADO)
            registro.gravar_material(material)
            if registro.ler_material(identidade) != material:
                raise ProvisionamentoCheckpointError("A releitura do material provisionado diverge.")
            _publicar_inicial(contexto, diretorio, material)
            registro.marcar(_PRONTO)
