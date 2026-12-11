"""Encerrar um processo de job junto com tudo que ele abriu (A04 da auditoria).

O processo de um job abre um ``tesseract.exe`` por página em leitura. No
Windows, encerrar só o processo do job (``terminate``) deixa esses netos
vivos: cada um termina a sua página sozinho, com a imagem dela e o texto
reconhecido em arquivo. Por isso, no Windows, cada processo de job entra num
**Job Object** logo depois de nascer:

- tudo o que ele abrir depois, em qualquer nível, entra no mesmo Job Object;
- :meth:`ArvoreDeProcessos.encerrar` derruba todos de uma vez
  (``TerminateJobObject``), sem a janela em que um ``taskkill /T`` lista a
  árvore e um tesseract novo nasce antes de ela ser encerrada;
- com ``KILL_ON_JOB_CLOSE``, se o próprio servidor morrer, o Windows fecha
  o Job Object e derruba a árvore junto.

Se o Job Object não puder ser criado ou o processo não puder entrar nele,
vale a reserva: ``taskkill /T /F /PID``, com o processo do job ainda vivo
(é por ele que o ``taskkill`` acha os filhos). Fora do Windows, nada muda:
o executor segue com ``terminate``/``kill``.

Só ``ctypes`` e ``taskkill``, que vêm com o Python e com o Windows: nenhuma
dependência nova.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import threading

__all__ = ["CODIGO_DE_SAIDA_ENCERRADO", "ArvoreDeProcessos", "encerrar_com_taskkill"]

_log = logging.getLogger(__name__)

#: O código de saída que o ``multiprocessing`` usa no ``terminate`` do
#: Windows (e que ele relata como ``-SIGTERM``). O Job Object encerra a
#: árvore com o mesmo código, para o executor ver o mesmo desfecho.
CODIGO_DE_SAIDA_ENCERRADO = 0x10000

_EH_WINDOWS = sys.platform == "win32"

#: Quanto esperar o ``taskkill`` responder.
_ESPERA_TASKKILL_SEGUNDOS = 10.0


def encerrar_com_taskkill(pid: int) -> bool:
    """``taskkill /T /F /PID``: o processo e todos os descendentes vivos.

    Só no Windows. ``True`` se o ``taskkill`` relatou sucesso. Precisa do
    processo ainda vivo: os filhos são achados pelo pai.
    """
    if not _EH_WINDOWS:
        return False
    try:
        # Argumentos fixos e sem shell: só o pid, que é um inteiro, varia.
        concluido = subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            capture_output=True,
            timeout=_ESPERA_TASKKILL_SEGUNDOS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        _log.warning("taskkill falhou para o processo de job %d", pid)
        return False
    return concluido.returncode == 0


if _EH_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _PROCESS_TERMINATE = 0x0001
    _PROCESS_SET_QUOTA = 0x0100
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _LimitesBasicos(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _LimitesEstendidos(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _LimitesBasicos),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    def _criar_job_object(pid: int) -> int | None:
        """Um Job Object com ``KILL_ON_JOB_CLOSE`` e o processo ``pid`` dentro."""
        job = _kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        limites = _LimitesEstendidos()
        limites.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        processo = None
        try:
            if not _kernel32.SetInformationJobObject(
                job,
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(limites),
                ctypes.sizeof(limites),
            ):
                raise OSError(ctypes.get_last_error())
            processo = _kernel32.OpenProcess(
                _PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid
            )
            if not processo:
                raise OSError(ctypes.get_last_error())
            if not _kernel32.AssignProcessToJobObject(job, processo):
                raise OSError(ctypes.get_last_error())
        except OSError:
            _kernel32.CloseHandle(job)
            return None
        finally:
            if processo:
                _kernel32.CloseHandle(processo)
        return int(job)


class ArvoreDeProcessos:
    """O processo de um job e tudo que ele abrir, para encerrar de uma vez.

    Crie com :meth:`do_processo` logo depois de o processo nascer, e feche
    com :meth:`fechar` quando ele terminar (fechar também derruba o que
    tiver sobrado da árvore). Segura para chamar de duas threads: a
    despachante e o desligamento do servidor podem encerrar a mesma árvore.
    """

    def __init__(self, pid: int, job: int | None) -> None:
        self._pid = pid
        self._job = job
        self._fechada = False
        self._trava = threading.Lock()

    @classmethod
    def do_processo(cls, pid: int) -> ArvoreDeProcessos:
        """Põe ``pid`` num Job Object, se der. Sem Job Object, vale o taskkill."""
        job = _criar_job_object(pid) if _EH_WINDOWS else None
        if _EH_WINDOWS and job is None:
            _log.warning(
                "processo de job %d fora de um Job Object; o encerramento usara"
                " taskkill /T",
                pid,
            )
        return cls(pid, job)

    @property
    def tem_job_object(self) -> bool:
        return self._job is not None

    def encerrar(self) -> bool:
        """Derruba o processo e todos os descendentes. ``True`` se agiu.

        Com Job Object, ``TerminateJobObject``; sem ele, no Windows,
        ``taskkill /T /F``. Fora do Windows não faz nada e devolve ``False``:
        quem chama segue com ``terminate``/``kill``.

        Depois de :meth:`fechar`, não faz nada: o processo já terminou, e o
        ``pid`` pode ter sido dado a outro processo.
        """
        with self._trava:
            if self._fechada:
                return False
            if self._job is not None:
                if _kernel32.TerminateJobObject(self._job, CODIGO_DE_SAIDA_ENCERRADO):
                    return True
                _log.warning(
                    "TerminateJobObject falhou para o processo de job %d; tentando"
                    " taskkill /T",
                    self._pid,
                )
            return encerrar_com_taskkill(self._pid)

    def fechar(self) -> None:
        """Fecha o Job Object. Com ``KILL_ON_JOB_CLOSE``, o que restar morre.

        Chame antes de fechar o processo (``BaseProcess.close``): enquanto o
        ``multiprocessing`` segura o processo, o Windows não reaproveita o
        ``pid``.
        """
        with self._trava:
            self._fechada = True
            if self._job is not None:
                _kernel32.CloseHandle(self._job)
                self._job = None
