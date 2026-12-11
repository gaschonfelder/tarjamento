"""Configuração da API, lida do ambiente.

Módulo a mais em relação à estrutura pedida (``app``/``jobs``/``schemas``/
``storage``), e de propósito: todos precisam dos mesmos parâmetros, e
deixá-los em qualquer um deles faria os outros importarem um módulo por uma
razão que não é a dele.

Todo valor tem default seguro; nenhum precisa estar no ambiente para a API
subir em loopback. Os que são decisão de segurança — ``host``, as pastas e
``ttl_segundos`` — estão comentados onde são definidos.

A senha de acesso NÃO mora aqui: ``Config`` viaja para o processo filho de
cada job (``redator.api.executor``), e a senha não tem nada a fazer lá. Ela
fica em ``redator.api.acesso``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "HOST_PADRAO",
    "MAXIMO_BYTES_PADRAO",
    "MAXIMO_EXPORTACOES_PADRAO",
    "PORTA_PADRAO",
    "TIMEOUT_JOB_BASE_SEGUNDOS",
    "TIMEOUT_JOB_POR_PAGINA_SEGUNDOS",
    "TIMEOUT_JOB_TETO_SEGUNDOS",
    "TTL_MAXIMO_PADRAO_SEGUNDOS",
    "TTL_PADRAO_SEGUNDOS",
    "Config",
    "eh_loopback",
]

#: Só loopback. Esta API devolve o VALOR REAL dos dados pessoais que detecta
#: (é o que a função de hover da revisão consome), então expô-la na rede é
#: decisão explícita de quem opera, nunca o default. Para rede interna,
#: ``REDATOR_API_HOST`` tem de ser escrito à mão — e aí a senha passa a ser
#: obrigatória (``redator.api.acesso``).
HOST_PADRAO = "127.0.0.1"
PORTA_PADRAO = 8731

#: 50 MB. Acima disso o upload é recusado antes de o corpo ser lido inteiro
#: (``redator.api.app.LimiteDeCorpo``).
MAXIMO_BYTES_PADRAO = 50 * 1024 * 1024

#: 30 minutos. É uma ferramenta de revisão em sessão: o tempo de uma pessoa
#: abrir o documento, revisar e baixar. Não há retenção depois disso.
TTL_PADRAO_SEGUNDOS = 30 * 60

#: 2 horas, contadas do upload. O prazo de 30 min é renovado a cada acesso da
#: interface a um job pronto (Fase 20, A08 da auditoria), para quem revisa
#: com calma não perder o trabalho; mas nunca passa deste teto. Nenhum
#: documento fica no servidor mais que isso, esteja alguém olhando ou não.
TTL_MAXIMO_PADRAO_SEGUNDOS = 2 * 60 * 60

#: Exportações ao mesmo tempo, cada uma no seu processo filho (Fase 20). A
#: exportação tem um OCR inteiro (o da verificação) e pico de ~550 MB num
#: documento digitalizado de 70 páginas; uma por vez, somada aos jobs, cabe
#: numa máquina de 4 GB. A segunda espera a primeira terminar.
MAXIMO_EXPORTACOES_PADRAO = 1

#: Jobs processados ao mesmo tempo, cada um no seu processo filho.
MAXIMO_JOBS_PADRAO = 2

#: Teto de tempo de um job, proporcional ao documento: base + um tanto por
#: página, até o teto. Estourado, o filho é encerrado à força — é o que
#: impede um PDF patológico de prender um processo para sempre. A base cobre
#: a subida do filho e a contagem de páginas, antes de o tamanho ser
#: conhecido. 20 s por página é ~3x a página mais lenta da média medida na
#: auditoria (6,4 s/página, OCR serial, máquina modesta). O teto de 1 h
#: alcança ~177 páginas; acima disso vale o teto. ``REDATOR_TIMEOUT_JOB``
#: fixa um valor único no lugar desta conta.
TIMEOUT_JOB_BASE_SEGUNDOS = 60
TIMEOUT_JOB_POR_PAGINA_SEGUNDOS = 20
TIMEOUT_JOB_TETO_SEGUNDOS = 3600

#: Intervalo da varredura de jobs vencidos dentro do próprio processo.
PURGA_PADRAO_SEGUNDOS = 300

_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


def eh_loopback(host: str) -> bool:
    """Se ``host`` (de bind ou de cliente) é a própria máquina."""
    return host in _LOOPBACK


def _pasta_do_usuario() -> Path:
    """``%LOCALAPPDATA%\\redator`` — fora do ``%TEMP%``, com o ACL do perfil.

    Deliberadamente NÃO ``C:\\ProgramData``: pasta criada lá herda leitura
    para todo usuário local, e os jobs guardam PDF com dado pessoal. Fora do
    Windows (sem ``LOCALAPPDATA``), ``~/.local/share/redator``.
    """
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "redator"
    return Path.home() / ".local" / "share" / "redator"


def _front_padrao() -> Path:
    """``frontend/dist`` do próprio repositório (instalação editável do uv)."""
    return Path(__file__).resolve().parents[3] / "frontend" / "dist"


def _inteiro_do_ambiente(nome: str, padrao: int) -> int:
    bruto = os.environ.get(nome)
    if bruto is None or not bruto.strip():
        return padrao
    try:
        valor = int(bruto)
    except ValueError as erro:
        raise ValueError(f"{nome} precisa ser um inteiro, recebido {bruto!r}") from erro
    if valor <= 0:
        raise ValueError(f"{nome} precisa ser positivo, recebido {valor}")
    return valor


def _inteiro_opcional_do_ambiente(nome: str) -> int | None:
    """Como :func:`_inteiro_do_ambiente`, mas ``None`` quando ausente."""
    bruto = os.environ.get(nome)
    if bruto is None or not bruto.strip():
        return None
    return _inteiro_do_ambiente(nome, 0)


def _caminho_do_ambiente(nome: str, padrao: Path) -> Path:
    bruto = os.environ.get(nome)
    return Path(bruto) if bruto and bruto.strip() else padrao


@dataclass(frozen=True, slots=True)
class Config:
    """Os parâmetros de uma instância da API.

    É picklable de propósito, e só carrega caminhos e números: é passada ao
    processo filho de cada job.
    """

    diretorio_base: Path
    tamanho_maximo_bytes: int = MAXIMO_BYTES_PADRAO
    ttl_segundos: int = TTL_PADRAO_SEGUNDOS
    #: O teto do prazo renovado, contado do upload. Abaixo de
    #: ``ttl_segundos`` não faz efeito: vale o ``ttl_segundos``.
    ttl_maximo_segundos: int = TTL_MAXIMO_PADRAO_SEGUNDOS
    host: str = HOST_PADRAO
    porta: int = PORTA_PADRAO
    maximo_jobs: int = MAXIMO_JOBS_PADRAO
    maximo_exportacoes: int = MAXIMO_EXPORTACOES_PADRAO
    #: ``None``: proporcional às páginas (:meth:`timeout_do_job`). Um número
    #: fixa o teto de todo job, qualquer que seja o tamanho.
    timeout_job_segundos: int | None = None
    timeout_job_base_segundos: int = TIMEOUT_JOB_BASE_SEGUNDOS
    timeout_job_por_pagina_segundos: int = TIMEOUT_JOB_POR_PAGINA_SEGUNDOS
    timeout_job_teto_segundos: int = TIMEOUT_JOB_TETO_SEGUNDOS
    #: OCRs simultâneos dentro de um job (``REDATOR_OCR_PARALELO``). ``None``:
    #: os núcleos divididos pelos jobs simultâneos (:attr:`ocr_paralelo_efetivo`).
    ocr_paralelo: int | None = None
    purga_segundos: int = PURGA_PADRAO_SEGUNDOS
    diretorio_log: Path | None = None
    diretorio_front: Path | None = None

    @classmethod
    def do_ambiente(cls) -> Config:
        """Lê o ambiente, caindo nos defaults para o que não estiver definido.

        Valor inválido levanta ``ValueError`` com o nome da variável: a
        subida falha em vez de seguir com o padrão em silêncio. O tempo limite
        do OCR (``REDATOR_OCR_TIMEOUT``) é lido pelo próprio motor, no
        processo do job, como ``TESSERACT_CMD``; aqui ele só é conferido, para
        o erro aparecer na subida e não no primeiro documento.
        """
        # Import tardio: este módulo é leve de propósito (vai para cada
        # processo filho), e o motor traz PyMuPDF, Pillow e pytesseract.
        from ..ocr.tesseract_engine import tempo_limite_do_ambiente

        base = _pasta_do_usuario()
        tempo_limite_do_ambiente()
        return cls(
            diretorio_base=_caminho_do_ambiente("REDATOR_API_DIR", base / "jobs"),
            tamanho_maximo_bytes=_inteiro_do_ambiente(
                "REDATOR_API_MAX_BYTES", MAXIMO_BYTES_PADRAO
            ),
            ttl_segundos=_inteiro_do_ambiente("REDATOR_API_TTL", TTL_PADRAO_SEGUNDOS),
            ttl_maximo_segundos=_inteiro_do_ambiente(
                "REDATOR_API_TTL_MAXIMO", TTL_MAXIMO_PADRAO_SEGUNDOS
            ),
            host=os.environ.get("REDATOR_API_HOST", "").strip() or HOST_PADRAO,
            porta=_inteiro_do_ambiente("REDATOR_API_PORT", PORTA_PADRAO),
            maximo_jobs=_inteiro_do_ambiente("REDATOR_MAX_JOBS", MAXIMO_JOBS_PADRAO),
            maximo_exportacoes=_inteiro_do_ambiente(
                "REDATOR_MAX_EXPORTACOES", MAXIMO_EXPORTACOES_PADRAO
            ),
            timeout_job_segundos=_inteiro_opcional_do_ambiente("REDATOR_TIMEOUT_JOB"),
            ocr_paralelo=_inteiro_opcional_do_ambiente("REDATOR_OCR_PARALELO"),
            purga_segundos=_inteiro_do_ambiente(
                "REDATOR_PURGA_SEGUNDOS", PURGA_PADRAO_SEGUNDOS
            ),
            diretorio_log=_caminho_do_ambiente("REDATOR_LOG_DIR", base / "logs"),
            diretorio_front=_caminho_do_ambiente("REDATOR_FRONT_DIR", _front_padrao()),
        )

    @property
    def exposto_na_rede(self) -> bool:
        """Se o bind alcança outra máquina — o caso que exige senha."""
        return not eh_loopback(self.host)

    @property
    def ocr_paralelo_efetivo(self) -> int:
        """``ocr_paralelo``, ou núcleos // ``maximo_jobs`` (no mínimo 1).

        Com o padrão, ``maximo_jobs`` jobs simultâneos, cada um com esta
        quantidade de tesseracts, não passam do número de núcleos. Mais que
        isso só disputa CPU (auditoria, seção 2.4). Definido à mão
        (``REDATOR_OCR_PARALELO``), vale o que foi escrito.
        """
        if self.ocr_paralelo is not None:
            return self.ocr_paralelo
        return max(1, (os.cpu_count() or 1) // max(1, self.maximo_jobs))

    def timeout_do_job(self, paginas: int | None) -> int:
        """Segundos que um job pode durar, contados da subida do processo filho.

        ``paginas`` é ``None`` enquanto o filho não contou as páginas: vale
        só a base. ``timeout_job_segundos`` definido fixa o valor para tudo.
        """
        if self.timeout_job_segundos is not None:
            return self.timeout_job_segundos
        if paginas is None:
            return self.timeout_job_base_segundos
        return min(
            self.timeout_job_teto_segundos,
            self.timeout_job_base_segundos
            + self.timeout_job_por_pagina_segundos * paginas,
        )
