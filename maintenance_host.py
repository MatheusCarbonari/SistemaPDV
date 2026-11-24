"""Host administrativo imutável reservado às etapas coordenadas T60."""

from __future__ import annotations

import ctypes
import sys


def administrador_elevado() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def main() -> int:
    if not administrador_elevado():
        return 5
    # O T60-C.4A instala somente o host independente. Nenhuma operação
    # privilegiada é publicada antes do contrato específico do T60-C.4.
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
