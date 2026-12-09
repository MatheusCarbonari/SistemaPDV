"""Contrato de console compartilhado pelas duas entradas gráficas."""

import ctypes
import sys

COMANDO_INSPECAO_GRAFICA = "--t60-inspecionar-checkpoint-grafico"
COMANDO_RECUPERACAO_GRAFICA = "--t60-recuperar-checkpoint-grafico"
COMANDOS_GRAFICOS = (COMANDO_INSPECAO_GRAFICA, COMANDO_RECUPERACAO_GRAFICA)


def exigir_console_grafico():
    if sys.platform != "win32":
        raise OSError("O comando exige console Windows interativo.")

    import msvcrt

    from services import diagnostico_win32 as win

    get_mode = win.api(
        win.KERNEL, "GetConsoleMode", win.BOOL, win.H, ctypes.POINTER(win.DWORD),
    )
    for fluxo in (sys.stdin, sys.stdout):
        modo = win.DWORD()
        if fluxo is None or not fluxo.isatty() or not get_mode(
            msvcrt.get_osfhandle(fluxo.fileno()), ctypes.byref(modo),
        ):
            raise OSError("O comando exige console Windows interativo, sem redirecionamento.")
