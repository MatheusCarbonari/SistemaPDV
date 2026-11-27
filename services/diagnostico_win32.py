"""Primitivas Win32 do diagnóstico isolado T60-C.5C."""

from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes as W
from pathlib import Path
import subprocess
from uuid import uuid4

from services.protocolo_diagnostico_service import CAPACIDADE


P = C.c_void_p
SZ = C.c_size_t
DWORD = W.DWORD
BOOL = W.BOOL
H = W.HANDLE
KERNEL = C.WinDLL("kernel32", use_last_error=True)
ADVAPI = C.WinDLL("advapi32", use_last_error=True)
USERENV = C.WinDLL("userenv", use_last_error=True)
INHERIT = 1
TIMEOUT = 258
LER_PIPE = 0x120089  # FILE_GENERIC_READ
ESCREVER_PIPE = 0x120116  # FILE_GENERIC_WRITE
_SDDL_CANAL = "O:BAD:P(A;;GA;;;SY)(A;;GA;;;BA)"


def api(dll, nome, resultado, *args):
    fn = getattr(dll, nome)
    fn.restype = resultado
    fn.argtypes = args
    return fn


def exigir(resultado):
    if not resultado:
        raise C.WinError(C.get_last_error())
    return resultado


close = api(KERNEL, "CloseHandle", BOOL, H)
local_free = api(KERNEL, "LocalFree", H, H)
current = api(KERNEL, "GetCurrentProcess", H)
wait = api(KERNEL, "WaitForSingleObject", DWORD, H, DWORD)
terminate = api(KERNEL, "TerminateProcess", BOOL, H, W.UINT)
set_handle = api(KERNEL, "SetHandleInformation", BOOL, H, DWORD, DWORD)
open_process = api(KERNEL, "OpenProcess", H, DWORD, BOOL, DWORD)
process_id = api(KERNEL, "GetProcessId", DWORD, H)
QUERY_PROCESS = 0x1000


@contextmanager
def handle(valor):
    exigir(valor)
    try:
        yield valor
    finally:
        close(valor)


def caminho_sistema(nome):
    buffer = C.create_unicode_buffer(32768)
    fn = api(KERNEL, "GetSystemDirectoryW", W.UINT, W.LPWSTR, W.UINT)
    quantidade = exigir(fn(buffer, len(buffer)))
    if quantidade >= len(buffer):
        raise OSError("diretório de sistema excede limite")
    return Path(buffer.value) / nome


class AtributosSeguranca(C.Structure):
    _fields_ = [("tamanho", DWORD), ("descritor", P), ("herdavel", BOOL)]


def _abrir_arquivo(caminho, acesso, compartilhamento, flags=0):
    abrir = api(KERNEL, "CreateFileW", H, W.LPCWSTR, DWORD, DWORD, P, DWORD, DWORD, H)
    objeto = abrir(str(caminho), acesso, compartilhamento, None, 3, flags, None)
    if objeto == P(-1).value:
        raise C.WinError(C.get_last_error())
    return exigir(objeto)


def fixar_leitura(caminho):
    # FILE_SHARE_READ exclui aberturas anteriores e novas com escrita ou exclusão.
    return handle(_abrir_arquivo(caminho, 0x80000000, 1, 0x00200000))


def canal_pedido():
    return _abrir_canal_pedido(_SDDL_CANAL)


@contextmanager
def _descritor_canal(sddl):
    converter = api(ADVAPI, "ConvertStringSecurityDescriptorToSecurityDescriptorW", BOOL,
                    W.LPCWSTR, DWORD, C.POINTER(P), P)
    descritor = P()
    exigir(converter(sddl, 1, C.byref(descritor), None))
    try:
        yield AtributosSeguranca(C.sizeof(AtributosSeguranca), descritor, False)
    finally:
        local_free(descritor)


@contextmanager
def _abrir_canal_pedido(sddl):
    nome = rf"\\.\pipe\Sistema-PDV-Diagnostico-{uuid4().hex}"
    with _descritor_canal(sddl) as atributos:
        criar = api(KERNEL, "CreateNamedPipeW", H, W.LPCWSTR, DWORD, DWORD, DWORD, DWORD, DWORD,
                    DWORD, C.POINTER(AtributosSeguranca))
        servidor = criar(nome, 0x80002, 0xC, 1, 4 * CAPACIDADE, 0, 1000, C.byref(atributos))
        if servidor == P(-1).value:
            raise C.WinError(C.get_last_error())
        with handle(servidor), handle(_abrir_arquivo(nome, 0x80000000, 0, 0x100000)) as cliente:
            conectar = api(KERNEL, "ConnectNamedPipe", BOOL, H, P)
            if not conectar(servidor, None) and C.get_last_error() != 535:  # ERROR_PIPE_CONNECTED
                raise C.WinError(C.get_last_error())
            yield servidor, cliente


def comprovar_servidor_canal(canal, supervisor):
    servidor = api(KERNEL, "GetNamedPipeServerProcessId", BOOL, H, C.POINTER(DWORD))
    pid = DWORD()
    exigir(servidor(canal, C.byref(pid)))
    if pid.value != exigir(process_id(supervisor)) or pid.value == exigir(process_id(current())):
        raise OSError("o servidor do canal não corresponde ao supervisor")

    # OWNER_SECURITY_INFORMATION. O kernel valida o direito de atribuir este proprietário.
    consultar = api(ADVAPI, "GetSecurityInfo", DWORD, H, C.c_int, DWORD, C.POINTER(P),
                    P, P, P, C.POINTER(P))
    dono, descritor = P(), P()
    erro = consultar(canal, 6, 1, C.byref(dono), None, None, None, C.byref(descritor))
    if erro:
        raise C.WinError(erro)
    try:
        if sid_texto(dono) not in {"S-1-5-32-544", "S-1-5-18"}:
            raise OSError("canal sem proprietário administrativo")
    finally:
        local_free(descritor)


def canal_resposta():
    return _abrir_canal_resposta(_SDDL_CANAL)


def _abrir_canal_resposta(sddl):
    ler, escrever = H(), H()
    criar = api(KERNEL, "CreatePipe", BOOL, C.POINTER(H), C.POINTER(H), P, DWORD)
    with _descritor_canal(sddl) as atributos:
        exigir(criar(C.byref(ler), C.byref(escrever), C.byref(atributos), 4 * CAPACIDADE))
    return ler.value, escrever.value


def enviar_quadro(canal, quadro):
    enviar = api(KERNEL, "WriteFile", BOOL, H, P, DWORD, C.POINTER(DWORD), P)
    total = DWORD()
    if len(quadro) != CAPACIDADE:
        raise ValueError("quadro com tamanho incorreto")
    exigir(enviar(canal, C.create_string_buffer(quadro), CAPACIDADE, C.byref(total), None))
    if total.value != CAPACIDADE:
        raise OSError("mensagem incompleta")


def receber_quadro(canal):
    consultar = api(KERNEL, "PeekNamedPipe", BOOL, H, P, DWORD, P, C.POINTER(DWORD), P)
    ler = api(KERNEL, "ReadFile", BOOL, H, P, DWORD, C.POINTER(DWORD), P)
    total = DWORD()
    exigir(consultar(canal, None, 0, None, C.byref(total), None))
    if total.value != CAPACIDADE:
        raise OSError("quadro ausente, incompleto ou duplicado")
    quadro = C.create_string_buffer(CAPACIDADE)
    exigir(ler(canal, quadro, CAPACIDADE, C.byref(total), None))
    if total.value != CAPACIDADE:
        raise OSError("mensagem incompleta")
    return quadro.raw


def comprovar_job_filho():
    fn = api(KERNEL, "IsProcessInJob", BOOL, H, H, C.POINTER(BOOL))
    associado = BOOL()
    exigir(fn(current(), None, C.byref(associado)))
    if not associado.value:
        raise OSError("o filho não pertence a um job")


def sid_texto(sid):
    texto = W.LPWSTR()
    converter = api(ADVAPI, "ConvertSidToStringSidW", BOOL, P, C.POINTER(W.LPWSTR))
    exigir(converter(sid, C.byref(texto)))
    try:
        return texto.value
    finally:
        local_free(C.cast(texto, P))


@contextmanager
def perfil(nome):
    sid = P()
    criar = api(USERENV, "CreateAppContainerProfile", C.c_long,
                W.LPCWSTR, W.LPCWSTR, W.LPCWSTR, P, DWORD, C.POINTER(P))
    apagar = api(USERENV, "DeleteAppContainerProfile", C.c_long, W.LPCWSTR)
    liberar = api(ADVAPI, "FreeSid", P, P)
    hr = criar(nome, nome, "Diagnostico isolado do Sistema-PDV", None, 0, C.byref(sid))
    if hr != 0:
        raise OSError(f"CreateAppContainerProfile falhou: HRESULT 0x{hr & 0xffffffff:08x}")
    try:
        yield sid, sid_texto(sid)
    finally:
        liberar(sid)
        hr = apagar(nome)
        if hr != 0:
            raise OSError(f"DeleteAppContainerProfile falhou: HRESULT 0x{hr & 0xffffffff:08x}")


def loopback_isento(sid):
    class SidAtributos(C.Structure):
        _fields_ = [("sid", P), ("atributos", DWORD)]

    firewall = C.WinDLL(str(caminho_sistema("FirewallAPI.dll")))
    consultar = api(firewall, "NetworkIsolationGetAppContainerConfig", DWORD,
                    C.POINTER(DWORD), C.POINTER(C.POINTER(SidAtributos)))
    equal = api(ADVAPI, "EqualSid", BOOL, P, P)
    heap = api(KERNEL, "GetProcessHeap", H)()
    liberar = api(KERNEL, "HeapFree", BOOL, H, DWORD, P)
    contagem = DWORD()
    lista = C.POINTER(SidAtributos)()
    erro = consultar(C.byref(contagem), C.byref(lista))
    if erro:
        raise C.WinError(erro)
    try:
        return any(equal(sid, lista[i].sid) for i in range(contagem.value))
    finally:
        if lista:
            for i in range(contagem.value):
                liberar(heap, 0, lista[i].sid)
            liberar(heap, 0, C.cast(lista, P))


@contextmanager
def duplicar_para_filho(objeto, acesso):
    novo = H()
    dup = api(KERNEL, "DuplicateHandle", BOOL, H, H, H, C.POINTER(H), DWORD, BOOL, DWORD)
    processo = current()
    exigir(dup(processo, objeto, processo, C.byref(novo), acesso, True, 0))
    with handle(novo.value) as valor:
        yield valor


def token(processo):
    abrir = api(ADVAPI, "OpenProcessToken", BOOL, H, DWORD, C.POINTER(H))
    consultar = api(ADVAPI, "GetTokenInformation", BOOL, H, C.c_int, P, DWORD, C.POINTER(DWORD))
    objeto = H()
    exigir(abrir(processo, 8, C.byref(objeto)))

    def info(categoria, fixo=False):
        if fixo:
            dados = DWORD()
            tamanho = DWORD()
            exigir(consultar(objeto, categoria, C.byref(dados), C.sizeof(dados), C.byref(tamanho)))
            return dados.value
        tamanho = DWORD()
        if consultar(objeto, categoria, None, 0, C.byref(tamanho)):
            raise OSError("consulta de token retornou tamanho inválido")
        if C.get_last_error() != 122 or not tamanho.value:
            raise C.WinError(C.get_last_error())
        dados = C.create_string_buffer(tamanho.value)
        exigir(consultar(objeto, categoria, dados, tamanho, C.byref(tamanho)))
        return dados

    with handle(objeto.value):
        container = bool(info(29, fixo=True))              # TokenIsAppContainer
        elevado = bool(info(20, fixo=True))                # TokenElevation
        restrito = bool(info(21, fixo=True))               # TokenHasRestrictions
        integridade = info(25)                             # TokenIntegrityLevel
        usuario = info(1)                                  # TokenUser
        dados_sid = info(31) if container else None
        privilegios = info(3)
        capacidades = info(30) if container else None       # TokenCapabilities
        return {
            "container": container,
            "elevado": elevado,
            "restrito": restrito,
            "integridade": sid_texto(P.from_buffer(integridade).value),
            "usuario": sid_texto(P.from_buffer(usuario).value),
            "sid_container": sid_texto(P.from_buffer(dados_sid).value) if container else None,
            "capacidades": DWORD.from_buffer(capacidades).value if container else None,
            "privilegios": _privilegios(privilegios),
        }


class GenericMapping(C.Structure):
    _fields_ = [(nome, DWORD) for nome in ("read", "write", "execute", "all")]


@contextmanager
def verificador_dacl(processo):
    """AccessCheck com o token do processo criado suspenso, sem abrir o recurso para escrita."""
    abrir = api(ADVAPI, "OpenProcessToken", BOOL, H, DWORD, C.POINTER(H))
    duplicar = api(ADVAPI, "DuplicateToken", BOOL, H, C.c_int, C.POINTER(H))
    ler_descritor = api(ADVAPI, "GetNamedSecurityInfoW", DWORD, W.LPCWSTR, C.c_int, DWORD,
                        P, P, P, P, C.POINTER(P))
    verificar = api(ADVAPI, "AccessCheck", BOOL, P, H, DWORD, C.POINTER(GenericMapping), P,
                    C.POINTER(DWORD), C.POINTER(DWORD), C.POINTER(BOOL))
    original, duplicado = H(), H()
    exigir(abrir(processo, 0xA, C.byref(original)))  # TOKEN_QUERY | TOKEN_DUPLICATE
    with handle(original.value):
        exigir(duplicar(original, 2, C.byref(duplicado)))  # SecurityImpersonation

    def direitos(caminho):
        descritor = P()
        erro = ler_descritor(str(caminho), 1, 7, None, None, None, None, C.byref(descritor))
        if erro != 0:
            raise C.WinError(erro)
        try:
            mapa = GenericMapping(0x120089, 0x120116, 0x1200A0, 0x1F01FF)
            privilegios = C.create_string_buffer(1024)
            tamanho, ganhos, permitido = DWORD(len(privilegios)), DWORD(), BOOL()
            exigir(verificar(descritor, duplicado, 0x02000000, C.byref(mapa), privilegios,
                             C.byref(tamanho), C.byref(ganhos), C.byref(permitido)))
            return ganhos.value if permitido.value else 0
        finally:
            local_free(descritor)

    with handle(duplicado.value):
        yield direitos


class Luid(C.Structure):
    _fields_ = [("lo", DWORD), ("hi", W.LONG)]


class LuidAtributos(C.Structure):
    _fields_ = [("luid", Luid), ("flags", DWORD)]


def _privilegios(dados):
    contagem = DWORD.from_buffer(dados).value
    lista = (LuidAtributos * contagem).from_buffer(dados, C.sizeof(DWORD))
    lookup = api(ADVAPI, "LookupPrivilegeNameW", BOOL,
                 W.LPCWSTR, C.POINTER(Luid), W.LPWSTR, C.POINTER(DWORD))
    saida = []
    for item in lista:
        nome = C.create_unicode_buffer(128)
        tamanho = DWORD(len(nome))
        exigir(lookup(None, C.byref(item.luid), nome, C.byref(tamanho)))
        saida.append({"nome": nome.value, "habilitado": bool(item.flags & 2)})
    return saida


def comprovar_token(dados, sid):
    if (
        not dados["container"] or dados["elevado"] or not dados["restrito"]
        or dados["sid_container"] != sid or dados["capacidades"] != 0
        or dados["integridade"] != "S-1-16-4096"
        or any(
            item["habilitado"] and item["nome"] != "SeChangeNotifyPrivilege"
            for item in dados["privilegios"]
        )
    ):
        raise OSError("token AppContainer sem capacidades não comprovado")


class Startup(C.Structure):
    _fields_ = [
        ("cb", DWORD), ("reserved", W.LPWSTR), ("desktop", W.LPWSTR), ("title", W.LPWSTR),
        *((nome, DWORD) for nome in ("x", "y", "xsize", "ysize", "xcount", "ycount", "fill", "flags")),
        ("show", W.WORD), ("reserved2n", W.WORD), ("reserved2", P),
        ("stdin", H), ("stdout", H), ("stderr", H),
    ]


class StartupEx(C.Structure):
    _fields_ = [("startup", Startup), ("lista", P)]


class ProcessInfo(C.Structure):
    _fields_ = [("processo", H), ("thread", H), ("pid", DWORD), ("tid", DWORD)]


class SecurityCaps(C.Structure):
    _fields_ = [("sid", P), ("caps", P), ("count", DWORD), ("reserved", DWORD)]


def criar_suspenso(imagem, argumentos, ambiente, sid, herdados, objeto_job):
    init = api(KERNEL, "InitializeProcThreadAttributeList", BOOL, P, DWORD, DWORD, C.POINTER(SZ))
    update = api(KERNEL, "UpdateProcThreadAttribute", BOOL, P, DWORD, SZ, P, SZ, P, P)
    apagar = api(KERNEL, "DeleteProcThreadAttributeList", None, P)
    criar = api(KERNEL, "CreateProcessW", BOOL, W.LPCWSTR, W.LPWSTR, P, P, BOOL,
                DWORD, P, W.LPCWSTR, C.POINTER(StartupEx), C.POINTER(ProcessInfo))
    tamanho = SZ()
    init(None, 3, 0, C.byref(tamanho))
    if not tamanho.value or C.get_last_error() != 122:
        raise OSError("lista de atributos indisponível")
    lista = C.create_string_buffer(tamanho.value)
    exigir(init(lista, 3, 0, C.byref(tamanho)))
    try:
        handles = (H * len(herdados))(*herdados)
        jobs = (H * 1)(objeto_job)
        caps = SecurityCaps(sid, None, 0, 0)
        exigir(update(lista, 0, 0x20002, handles, C.sizeof(handles), None, None))
        exigir(update(lista, 0, 0x20009, C.byref(caps), C.sizeof(caps), None, None))
        # Vincula o Job na criação, eliminando a janela entre CreateProcess e Assign.
        exigir(update(lista, 0, 0x2000D, jobs, C.sizeof(jobs), None, None))
        startup = StartupEx()
        startup.startup.cb = C.sizeof(StartupEx)
        startup.lista = C.cast(lista, P)
        info = ProcessInfo()
        comando = C.create_unicode_buffer(subprocess.list2cmdline([str(imagem), *argumentos]))
        bloco = C.create_unicode_buffer(
            "\0".join(f"{k}={v}" for k, v in sorted(ambiente.items(), key=lambda par: par[0].upper()))
            + "\0"
        )
        flags = 0x4 | 0x80000 | 0x400  # SUSPENDED | EXTENDED_STARTUPINFO | UNICODE_ENVIRONMENT
        exigir(criar(str(imagem), comando, None, None, True, flags,
                     bloco, str(imagem.parent), C.byref(startup), C.byref(info)))
        return info
    finally:
        apagar(lista)


def imagem_processo(processo):
    consultar = api(KERNEL, "QueryFullProcessImageNameW", BOOL, H, DWORD, W.LPWSTR, C.POINTER(DWORD))
    buffer = C.create_unicode_buffer(32768)
    tamanho = DWORD(len(buffer))
    exigir(consultar(processo, 0, buffer, C.byref(tamanho)))
    return Path(buffer.value)


def nascimento(processo):
    ler = api(KERNEL, "GetProcessTimes", BOOL, H, *(C.POINTER(W.FILETIME),) * 4)
    criado, saiu, kernel, usuario = (W.FILETIME() for _ in range(4))
    exigir(ler(processo, C.byref(criado), C.byref(saiu), C.byref(kernel), C.byref(usuario)))
    return (criado.dwHighDateTime << 32) | criado.dwLowDateTime


class LimitesBasicos(C.Structure):
    _fields_ = [
        ("processo", C.c_longlong), ("job", C.c_longlong), ("flags", DWORD),
        ("working_min", SZ), ("working_max", SZ), ("limite_processos", DWORD),
        ("afinidade", SZ), ("prioridade", DWORD), ("agendamento", DWORD),
    ]


class LimitesJob(C.Structure):
    _fields_ = [
        ("basicos", LimitesBasicos), ("io", C.c_ulonglong * 6),
        ("mem_processo", SZ), ("mem_job", SZ), ("pico_processo", SZ), ("pico_job", SZ),
    ]


@contextmanager
def job():
    criar = api(KERNEL, "CreateJobObjectW", H, P, W.LPCWSTR)
    limitar = api(KERNEL, "SetInformationJobObject", BOOL, H, C.c_int, P, DWORD)
    with handle(criar(None, None)) as objeto:
        limites = LimitesJob()
        limites.basicos.flags = 0x2000 | 0x8  # KILL_ON_JOB_CLOSE | ACTIVE_PROCESS
        limites.basicos.limite_processos = 1  # onedir roda em um único processo
        exigir(limitar(objeto, 9, C.byref(limites), C.sizeof(limites)))
        yield objeto


def comprovar_associacao(objeto, processo, pid):
    fn = api(KERNEL, "IsProcessInJob", BOOL, H, H, C.POINTER(BOOL))
    associado = BOOL()
    exigir(fn(processo, objeto, C.byref(associado)))
    if not associado.value or membros(objeto) != (pid,):
        raise OSError("associação inicial ao job não comprovada")


def retomar(thread):
    fn = api(KERNEL, "ResumeThread", DWORD, H)
    resultado = fn(thread)
    if resultado != 1:
        raise OSError(f"contagem de suspensão inesperada: {resultado}")


def membros(objeto):
    class Pids(C.Structure):
        _fields_ = [("atribuidos", DWORD), ("contagem", DWORD), ("pids", SZ * 8)]

    consultar = api(KERNEL, "QueryInformationJobObject", BOOL, H, C.c_int, P, DWORD, P)
    resultado = Pids()
    exigir(consultar(objeto, 3, C.byref(resultado), C.sizeof(resultado), None))
    return tuple(resultado.pids[:resultado.contagem])


def encerrar_job(objeto):
    encerrar = api(KERNEL, "TerminateJobObject", BOOL, H, W.UINT)
    exigir(encerrar(objeto, 55))


def codigo_saida(processo):
    consultar = api(KERNEL, "GetExitCodeProcess", BOOL, H, C.POINTER(DWORD))
    codigo = DWORD()
    exigir(consultar(processo, C.byref(codigo)))
    return codigo.value
