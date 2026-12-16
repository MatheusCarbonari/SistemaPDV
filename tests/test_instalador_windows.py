import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from services.contexto_instalacao_service import (
    AMBIENTE_HOMOLOGACAO_ID,
    AMBIENTE_PRODUCAO_ID,
    PRODUTO_ID,
)
from services.layout_publicavel_service import (
    criar_identificador_versao,
    serializar_json_canonico,
)
from tools.empacotamento_windows import EmpacotamentoInvalidoError
from tools.instalador_windows import (
    gerar_integridade_host,
    gerar_integridade_lancador,
    gerar_integridade_payload,
    validar_fonte_instalador,
    validar_saida_instalador,
)

RAIZ_PROJETO = Path(__file__).resolve().parent.parent
SCRIPT_INNO = RAIZ_PROJETO / "installer" / "windows" / "Sistema-PDV.iss"
HELPER = (
    RAIZ_PROJETO / "installer" / "windows" / "provision_installation.ps1"
)


def _criar_distribuicao_t59(raiz: Path) -> Path:
    distribuicao = raiz / "Sistema-PDV"
    (distribuicao / "_internal").mkdir(parents=True)
    (distribuicao / "Sistema-PDV.exe").write_bytes(b"executavel de teste")
    (distribuicao / "_internal" / "python314.dll").write_bytes(b"runtime")
    (raiz / "Sistema-PDV-Launcher.exe").write_bytes(b"launcher")
    host = raiz / "Sistema-PDV-Maintenance"
    (host / "_internal").mkdir(parents=True)
    (host / "Sistema-PDV-Maintenance.exe").write_bytes(b"maintenance")
    (host / "_internal" / "python314.dll").write_bytes(b"runtime")
    gerar_integridade_host(raiz)
    grafico = raiz / "Sistema-PDV-Graphic-Trust"
    runtime_grafico = grafico / "_graphic-trust-runtime"
    runtime_grafico.mkdir(parents=True)
    (grafico / "Sistema-PDV-Graphic-Trust.exe").write_bytes(b"lancador grafico de teste")
    (runtime_grafico / "python314.dll").write_bytes(b"runtime grafico")
    gerar_integridade_lancador(grafico)
    gerar_integridade_payload(
        raiz,
        versao_aplicativo="0.1.0",
        build_id="win-test",
    )
    return raiz


def test_fonte_do_instalador_aceita_distribuicao_t59_sem_dados(tmp_path) -> None:
    distribuicao = _criar_distribuicao_t59(tmp_path)

    validar_fonte_instalador(distribuicao, SCRIPT_INNO, HELPER, _pin_host(distribuicao), _pin_lancador(distribuicao))


def _pin_host(distribuicao):
    return hashlib.sha256((distribuicao / "maintenance-host-integrity.json").read_bytes()).hexdigest()


def _pin_lancador(distribuicao):
    manifesto = distribuicao / "Sistema-PDV-Graphic-Trust" / "graphic-trust-launcher-integrity.json"
    return hashlib.sha256(manifesto.read_bytes()).hexdigest()


def test_fonte_recusa_lancador_grafico_adulterado(tmp_path):
    distribuicao = _criar_distribuicao_t59(tmp_path)
    (distribuicao / "Sistema-PDV-Graphic-Trust/_graphic-trust-runtime/python314.dll").write_bytes(b"alterada")
    with pytest.raises(EmpacotamentoInvalidoError, match="lançador gráfico"):
        validar_fonte_instalador(distribuicao, SCRIPT_INNO, HELPER, _pin_host(distribuicao), _pin_lancador(distribuicao))


def test_fonte_recusa_host_e_inventario_recriados_com_pin_anterior(tmp_path):
    distribuicao = _criar_distribuicao_t59(tmp_path)
    pin = _pin_host(distribuicao)
    (distribuicao / "Sistema-PDV-Maintenance/_internal/python314.dll").write_bytes(b"alterada")
    (distribuicao / "maintenance-host-integrity.json").unlink()
    gerar_integridade_host(distribuicao)
    with pytest.raises(EmpacotamentoInvalidoError, match="host administrativo"):
        validar_fonte_instalador(distribuicao, SCRIPT_INNO, HELPER, pin, _pin_lancador(distribuicao))


def test_fonte_do_instalador_recusa_payload_alterado_apos_inventario(tmp_path) -> None:
    distribuicao = _criar_distribuicao_t59(tmp_path)
    (distribuicao / "Sistema-PDV" / "Sistema-PDV.exe").write_bytes(b"alterado")

    with pytest.raises(EmpacotamentoInvalidoError, match="inventário protegido"):
        validar_fonte_instalador(distribuicao, SCRIPT_INNO, HELPER, _pin_host(distribuicao), _pin_lancador(distribuicao))


def test_fonte_do_instalador_recusa_identificador_divergente_do_inventario(tmp_path):
    distribuicao = _criar_distribuicao_t59(tmp_path)
    inventario = distribuicao / "payload-integrity.json"
    documento = json.loads(inventario.read_bytes())
    documento["version_id"] = criar_identificador_versao("0.1.0", "outro-build")
    inventario.write_bytes(serializar_json_canonico(documento) + b"\n")

    with pytest.raises(EmpacotamentoInvalidoError, match="inventário protegido"):
        validar_fonte_instalador(distribuicao, SCRIPT_INNO, HELPER, _pin_host(distribuicao), _pin_lancador(distribuicao))


@pytest.mark.parametrize(
    "relativo",
    [
        "data/sistema_acougue.db",
        "logs/sistema-pdv.log",
        "backup/copia.db",
        "_internal/.env.production",
        "_internal/segredo.pfx",
    ],
)
def test_fonte_do_instalador_recusa_dados_operacionais(
    tmp_path,
    relativo,
) -> None:
    distribuicao = _criar_distribuicao_t59(tmp_path)
    proibido = distribuicao / relativo
    proibido.parent.mkdir(parents=True, exist_ok=True)
    proibido.write_bytes(b"nao incluir")

    with pytest.raises(EmpacotamentoInvalidoError):
        validar_fonte_instalador(distribuicao, SCRIPT_INNO, HELPER, _pin_host(distribuicao), _pin_lancador(distribuicao))


def test_script_inno_define_instalacoes_isoladas_e_sem_atualizacao() -> None:
    texto = SCRIPT_INNO.read_text(encoding="utf-8")

    assert '#define StableAppId "Sistema-PDV-Producao"' in texto
    assert '#define StableAppId "Sistema-PDV-Homologacao"' in texto
    assert "DefaultDirName={autopf}\\Sistema-PDV\\{#EnvironmentDir}" in texto
    assert "{commonappdata}\\Sistema-PDV\\{#EnvironmentDir}" in texto
    assert "UsePreviousAppDir=no" in texto
    assert "DisableDirPage=yes" in texto
    assert "PrivilegesRequired=admin" in texto
    assert "ArchitecturesAllowed=x64compatible" in texto
    assert "ArchitecturesInstallIn64BitMode=x64compatible" in texto
    assert "Root: HKLM64" in texto
    assert "uninsdeletekey" in texto


def test_atalhos_e_desinstalacao_preservam_dados() -> None:
    texto = SCRIPT_INNO.read_text(encoding="utf-8")

    assert "{commonprograms}\\{#AppDisplayName}" in texto
    assert "{commondesktop}\\{#AppDisplayName}" in texto
    assert "Flags: unchecked" in texto
    assert 'Type: files; Name: "{app}\\active-version.json"' in texto
    trecho_desinstalacao = texto.split("[UninstallDelete]", maxsplit=1)[1].split(
        "[Registry]", maxsplit=1
    )[0]
    assert "{commonappdata}" not in trecho_desinstalacao
    assert "[Run]" not in texto
    assert "CloseApplications=no" in texto
    assert "RestartApplications=no" in texto
    assert "InitializeUninstall" in texto


def test_provisionamento_publica_idle_somente_na_finalizacao() -> None:
    texto = HELPER.read_text(encoding="utf-8")
    inicio = texto.index('New-MaintenanceDocument $newId "INSTALLING"')
    descritor = texto.index("Write-NewUtf8Json $descriptorPath $descriptor")
    integridade = texto.index("    Assert-PayloadIntegrity\n", inicio)
    idle = texto.index('New-MaintenanceDocument $InstallationId "IDLE"')

    assert inicio < integridade < descritor < idle
    assert "RegistryView]::Registry64" in texto
    assert "Assert-NoExistingRegistry" in texto
    assert "Assert-NewInstallation" in texto
    assert "Assert-DirectoryContract" in texto
    assert "Get-CimInstance Win32_Process" in texto
    assert "OpenExisting($mutexName)" in texto
    assert "MutexOwnedByInstaller" in texto
    assert "Add-LocalGroupMember" not in texto
    assert "taskkill" not in texto.casefold()
    assert "Stop-Process" not in texto

    script_inno = SCRIPT_INNO.read_text(encoding="utf-8")
    assert "AcquireAdministrativeMutex" in script_inno
    assert "DeinitializeSetup" in script_inno
    assert "DeinitializeUninstall" in script_inno


def test_mutex_de_manutencao_tem_contrato_compartilhado_e_acl_administrativa(
) -> None:
    script_inno = SCRIPT_INNO.read_text(encoding="utf-8")

    assert f'#define ProductId "{PRODUTO_ID}"' in script_inno
    assert f'#define EnvironmentId "{AMBIENTE_PRODUCAO_ID}"' in script_inno
    assert f'#define EnvironmentId "{AMBIENTE_HOMOLOGACAO_ID}"' in script_inno
    assert (
        '#define AppMutexName "Global\\Sistema-PDV-" + ProductId + "-" + '
        "EnvironmentId"
    ) in script_inno
    assert "D:P(A;;GA;;;SY)(A;;GA;;;BA)" in script_inno
    prepare = script_inno.split("function PrepareToInstall", 1)[1].split("procedure CurStepChanged", 1)[0]
    captura = prepare.index("if not CaptureBegin(")
    leitura = prepare.index("if not LoadStringFromFile")
    assert prepare.index("if not AcquireAdministrativeMutex() then") < captura < leitura
    assert " -MutexOwnedByInstaller" in prepare[captura:leitura]
    assert "Exit;" in prepare[captura:leitura]
    assert "AppMutex={#AppMutexName}" in script_inno
    assert "ReleaseAdministrativeMutex" in script_inno


def test_acls_protegem_manifestos_e_rejeitam_escrita_inesperada() -> None:
    texto = HELPER.read_text(encoding="utf-8")

    assert '@{ Path = $manifests; Rights = "ReadAndExecute" }' in texto
    assert texto.count(") $operatorsSid \"ReadAndExecute\" $false") >= 4
    assert texto.count('"manifests"') >= 2
    assert "Uma identidade não autorizada recebeu escrita em $path." in texto
    assert "Operadores receberam controle administrativo em $path." in texto
    assert '$sid -ne "S-1-5-18"' in texto
    assert '$sid -ne "S-1-5-32-544"' in texto
    assert "$sid -ne $operatorsSid.Value" in texto


def test_falha_apos_inicio_mantem_estado_restritivo() -> None:
    texto = HELPER.read_text(encoding="utf-8")
    installing = texto.index('New-MaintenanceDocument $newId "INSTALLING"')
    demais_diretorios = texto.index("foreach ($directoryContract")
    retorno_identidade = texto.index(
        "[IO.File]::WriteAllText($InstallationIdFile, $newId"
    )
    idle = texto.index('New-MaintenanceDocument $InstallationId "IDLE"')

    assert installing < demais_diretorios < retorno_identidade < idle


def test_auditoria_recusa_helper_sem_protecao_dos_manifestos(tmp_path) -> None:
    distribuicao = _criar_distribuicao_t59(tmp_path / "fonte")
    helper_incompleto = tmp_path / "provision_installation.ps1"
    helper_incompleto.write_text(
        HELPER.read_text(encoding="utf-8").replace(
            '@{ Path = $manifests; Rights = "ReadAndExecute" }',
            "",
        ),
        encoding="utf-8",
    )

    with pytest.raises(EmpacotamentoInvalidoError, match="incompleto"):
        validar_fonte_instalador(distribuicao, SCRIPT_INNO, helper_incompleto, _pin_host(distribuicao), _pin_lancador(distribuicao))


def test_auditoria_recusa_helper_sem_rejeicao_de_escrita_inesperada(
    tmp_path,
) -> None:
    distribuicao = _criar_distribuicao_t59(tmp_path / "fonte")
    helper_inseguro = tmp_path / "provision_installation.ps1"
    helper_inseguro.write_text(
        HELPER.read_text(encoding="utf-8").replace(
            "Uma identidade não autorizada recebeu escrita",
            "Permissão aceita",
        ),
        encoding="utf-8",
    )

    with pytest.raises(EmpacotamentoInvalidoError, match="incompleto"):
        validar_fonte_instalador(distribuicao, SCRIPT_INNO, helper_inseguro, _pin_host(distribuicao), _pin_lancador(distribuicao))


@pytest.mark.skipif(sys.platform != "win32", reason="contrato Windows")
def test_preflight_preserva_dados_existentes(tmp_path) -> None:
    powershell = Path(
        r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    )
    dados = tmp_path / "ProgramData" / "Sistema-PDV" / "Producao"
    dados.mkdir(parents=True)
    marcador = dados / "preservar.txt"
    marcador.write_text("dados existentes", encoding="utf-8")
    instalacao = tmp_path / "ProgramFiles" / "Sistema-PDV" / "Producao"
    executavel = instalacao / "Sistema-PDV.exe"

    resultado = subprocess.run(
        [
            str(powershell),
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(HELPER),
            "-Mode",
            "preflight",
            "-Environment",
            "PRODUCAO",
            "-EnvironmentId",
            "58450fc4-001f-4ce0-b8d2-26c86f436322",
            "-InstallRoot",
            str(instalacao),
            "-ExecutablePath",
            str(executavel),
            "-ProgramDataRoot",
            str(dados),
            "-AppId",
            "Sistema-PDV-Producao",
            "-VersionId",
            criar_identificador_versao("0.1.0", "win-test"),
            "-ApplicationVersion",
            "0.1.0",
            "-BuildId",
            "win-test",
            "-PackageId",
            "initial-win-test",
            "-IntegritySha256",
            "0" * 64,
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert resultado.returncode != 0
    assert marcador.read_text(encoding="utf-8") == "dados existentes"
    assert not instalacao.exists()


def test_roteiro_compila_em_diretorio_isolado_e_publica_ao_final() -> None:
    texto = (
        RAIZ_PROJETO / "scripts" / "build_installer_windows.ps1"
    ).read_text(encoding="utf-8")

    assert '"t60-" + [guid]::NewGuid()' in texto
    assert "validar-fonte" in texto
    assert "validar-saida" in texto
    assert "Inno Setup 7" in texto
    assert "tools.empacotamento_windows publicar" in texto
    assert texto.index("validar-saida") < texto.index(
        "tools.empacotamento_windows publicar"
    )


def test_saida_exige_os_dois_instaladores_e_nenhum_extra(tmp_path) -> None:
    for ambiente in ("Producao", "Homologacao"):
        (tmp_path / f"Sistema-PDV-{ambiente}-0.1.0-Setup.exe").write_bytes(
            b"setup"
        )

    saida = validar_saida_instalador(tmp_path)

    assert len(saida) == 2
    (tmp_path / "inesperado.txt").write_text("x", encoding="utf-8")
    with pytest.raises(EmpacotamentoInvalidoError):
        validar_saida_instalador(tmp_path)


@pytest.mark.skipif(sys.platform != "win32", reason="contrato Windows")
def test_helper_powershell_possui_sintaxe_valida() -> None:
    powershell = Path(
        r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    )
    comando = (
        "$tokens=$null;$errors=$null;"
        "[System.Management.Automation.Language.Parser]::ParseFile("
        f"'{HELPER}',[ref]$tokens,[ref]$errors)|Out-Null;"
        "if($errors.Count){$errors|ForEach-Object{Write-Error $_.Message};exit 1}"
    )

    resultado = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command", comando],
        check=False,
        capture_output=True,
        text=True,
    )

    assert resultado.returncode == 0, resultado.stderr


def _localizar_iscc_7() -> Path | None:
    localizado = shutil.which("ISCC.exe")
    candidatos = [
        Path(os.environ["INNO_SETUP_ISCC"])
        if os.environ.get("INNO_SETUP_ISCC")
        else None,
        Path(localizado) if localizado else None,
        Path(r"C:\Program Files\Inno Setup 7\ISCC.exe"),
        Path(r"C:\Program Files (x86)\Inno Setup 7\ISCC.exe"),
    ]
    return next((item for item in candidatos if item and item.is_file()), None)


@pytest.mark.skipif(_localizar_iscc_7() is None, reason="Inno Setup 7 ausente")
def test_script_inno_compila_para_os_dois_ambientes(tmp_path) -> None:
    distribuicao = _criar_distribuicao_t59(tmp_path / "fonte")
    saida = tmp_path / "saida"
    saida.mkdir()
    iscc = _localizar_iscc_7()
    assert iscc is not None

    for codigo in (1, 2):
        resultado = subprocess.run(
            [
                str(iscc),
                "/Qp",
                f"-DAmbienteCodigo={codigo}",
                f"-DSourceDir={distribuicao}",
                f"-DOutputDir={saida}",
                "-DAppVersion=0.1.0",
                "-DHostIntegritySha256=" + _pin_host(distribuicao),
                "-DGraphicTrustIntegritySha256=" + _pin_lancador(distribuicao),
                str(SCRIPT_INNO),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        assert resultado.returncode == 0, resultado.stdout + resultado.stderr

    validar_saida_instalador(saida)


@pytest.mark.parametrize("change", ["implicit", "shared", "writer"])
def test_build_recusa_registro_fora_da_remocao_individual(tmp_path, change):
    source = SCRIPT_INNO.read_text(encoding="utf-8")
    if change == "implicit":
        source = source.replace("dontcreatekey ", "")
    elif change == "shared":
        source = source.replace(r"\{code:GetInstallationId}", "")
    else:
        source = source.replace("[Icons]", 'Root: HKLM64; Subkey: "SOFTWARE\\Sistema-PDV"\n[Icons]')
    bad = tmp_path / "unsafe.iss"
    bad.write_text(source, encoding="utf-8")
    dist = _criar_distribuicao_t59(tmp_path / "dist")
    with pytest.raises(EmpacotamentoInvalidoError, match="incompleto|Registro"):
        validar_fonte_instalador(dist, bad, HELPER, _pin_host(dist), _pin_lancador(dist))


def test_catalogo_serializa_instalacao_e_remocao():
    code = SCRIPT_INNO.read_text(encoding="utf-8")
    locks = code.split("function AcquireAdministrativeMutex()", 1)[1].split("function ValidInstallationId", 1)[0]
    assert locks.index("{#AppMutexName}") < locks.index("{#CatalogMutexName}")
    assert locks.index("ReleaseExclusiveMutex(CatalogMutex)") < locks.rindex("ReleaseExclusiveMutex(AdministrativeMutex)")
    assert '#define CatalogMutexName "Global\\Sistema-PDV-" + ProductId + "-InstallationCatalog"' in code
    setup = code.split("function PrepareToInstall", 1)[1].split("procedure CurStepChanged", 1)[0]
    assert setup.index("AcquireAdministrativeMutex()") < setup.index("CaptureBegin(")
    assert setup.index("ValidInstallationId(InstallationId)") < setup.index("ProvisioningStarted := True")
    uninstall = code.split("function InitializeUninstall", 1)[1]
    assert uninstall.index("AcquireAdministrativeMutex()") < uninstall.index("'check-running'")
    assert "ReleaseAdministrativeMutex();" in uninstall.split("procedure DeinitializeUninstall", 1)[1]


@pytest.mark.skipif(_localizar_iscc_7() is None, reason="Inno Setup 7 ausente")
def test_mutex_catalogo_real_exclui_outro_ambiente(tmp_path):
    from uuid import uuid4

    code = SCRIPT_INNO.read_text(encoding="utf-8")
    env = "Local\\PDV-env-" + uuid4().hex
    catalog = "Local\\PDV-cat-" + uuid4().hex
    definitions = code.split("[Code]", 1)[1].split("function QuoteArgument", 1)[0]
    locks = code[code.index("function AcquireExclusiveMutex"):code.index("function ValidInstallationId")]
    source = tmp_path / "lock.iss"
    source.write_text(
        "[Setup]\nAppName=PDV Catalog Test\nAppVersion=1\nPrivilegesRequired=lowest\n"
        "DefaultDirName={tmp}\\Unused\nOutputDir=.\nOutputBaseFilename=mutex-test\nUninstallable=no\n"
        "[Code]\n" + definitions + locks.replace("{#AppMutexName}", env).replace("{#CatalogMutexName}", catalog)
        + r"""
function InitializeSetup(): Boolean;
var
  Other: THandle;
begin
  Result := False;
  if not AcquireAdministrativeMutex() then Exit;
  Other := 0;
  if AcquireExclusiveMutex('CATALOG_TEST', Other) then Exit;
  ReleaseAdministrativeMutex();
  if not AcquireExclusiveMutex('CATALOG_TEST', Other) then Exit;
  if AcquireAdministrativeMutex() then Exit;
  if AdministrativeMutex <> 0 then Exit;
  ReleaseExclusiveMutex(Other);
  if not AcquireAdministrativeMutex() then Exit;
  ReleaseAdministrativeMutex();
  Log('PDV_CATALOG_TEST_OK');
end;
""".replace("CATALOG_TEST'", catalog + "'"), encoding="utf-8",
    )
    subprocess.run([str(_localizar_iscc_7()), "/Qp", str(source)], timeout=60, check=True)
    log = tmp_path / "mutex.log"
    result = subprocess.run([str(tmp_path / "mutex-test.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES",
                             "/NORESTART", f"/LOG={log}"], timeout=60, check=False)
    assert result.returncode != 0
    assert "PDV_CATALOG_TEST_OK" in log.read_text(encoding="utf-8-sig")


@pytest.mark.skipif(_localizar_iscc_7() is None, reason="Inno Setup 7 ausente")
def test_inno_remove_so_uuid_publicado_sem_recriar_chave(tmp_path):
    import winreg
    from uuid import uuid4

    # Pacote sem payload, atalhos, entrada de desinstalação do Windows ou acesso a HKLM.
    root = "PDV-Test-" + uuid4().hex
    first, second, missing = (str(uuid4()) for _ in range(3))
    app = tmp_path / "empty"
    registry = SCRIPT_INNO.read_text(encoding="utf-8").split("[Registry]")[1].split("[Icons]")[0].strip()
    registry = registry.replace("HKLM64", "HKCU64").replace("Sistema-PDV", root)
    source = tmp_path / "remove.iss"
    source.write_text(
        f"[Setup]\nAppName={root}\nAppVersion=1\nAppId={root}\nDefaultDirName={app}\n"
        "PrivilegesRequired=lowest\nCreateUninstallRegKey=no\nUninstallable=yes\n"
        "OutputDir=.\nOutputBaseFilename=remove-test\n[Registry]\n"
        + registry.replace("{code:GetInstallationId}", first) + "\n"
        + registry.replace("{code:GetInstallationId}", missing) + "\n", encoding="utf-8",
    )
    subprocess.run([str(_localizar_iscc_7()), "/Qp", str(source)], timeout=60, check=True)
    args = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]
    with (
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Software", 0, winreg.KEY_ALL_ACCESS | winreg.KEY_WOW64_64KEY) as sw,
        winreg.CreateKeyEx(sw, root, 0, winreg.KEY_ALL_ACCESS) as base,
    ):
        try:
            with winreg.CreateKeyEx(base, "Installations", 0, winreg.KEY_ALL_ACCESS) as catalog:
                try:
                    for identity in (first, second):
                        with winreg.CreateKey(catalog, identity) as key:
                            winreg.SetValueEx(key, "InstallationId", 0, winreg.REG_SZ, identity)
                    subprocess.run([str(tmp_path / "remove-test.exe"), *args], timeout=60, check=True)
                    assert winreg.QueryInfoKey(catalog)[0] == 2
                    subprocess.run([str(app / "unins000.exe"), *args], timeout=60, check=True)
                    assert winreg.QueryInfoKey(catalog)[0] == 1
                    with winreg.OpenKey(catalog, second) as key:
                        assert winreg.QueryValueEx(key, "InstallationId")[0] == second
                finally:
                    for identity in (first, second, missing):
                        try:
                            winreg.DeleteKey(catalog, identity)
                        except FileNotFoundError:
                            pass
            winreg.DeleteKey(base, "Installations")
        finally:
            winreg.DeleteKey(sw, root)
