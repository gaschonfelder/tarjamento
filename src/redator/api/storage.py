"""Armazenamento temporário de um job: PDF original e resultado.

**Escolha: diretório por job no disco, e não um dict em memória.** O dict
seria mais simples, mas não funcionaria: cada job roda num processo filho
próprio (``redator.api.executor``, Fase 8), e o filho escreve o que o
servidor precisa ler de volta.

**O que fica no disco, e o que não fica.** Ficam o PDF original
(``original.pdf``), o resultado (``resultado.json``), que contém os valores
reais dos dados pessoais detectados, e — só depois de ``POST .../exportar``
(Fase 4) — o PDF redigido (``redigido.pdf``). Fica também ``paginas.txt``,
só com o número de páginas do PDF, que o executor lê para dimensionar o
tempo limite do job (Fase 17).

Fica ainda ``extracao.json.gz`` (Fase 20): a extração que a detecção viu —
texto, caixa de cada caractere e palavras de baixa confiança, inclusive o
que veio de OCR —, gravada pelo processo do job para a exportação não
refazer o OCR do original. Tem o mesmo dado pessoal do ``original.pdf`` e
do ``resultado.json``, na mesma pasta, e morre com eles. Leva o ``sha256``
do original: se não bater, ou se o arquivo não puder ser lido, a exportação
extrai de novo do PDF, como antes da Fase 20. Durante o OCR, porém, a imagem de cada página e o
texto reconhecido dela passam alguns segundos em arquivo, porque é assim
que o ``pytesseract`` conversa com o Tesseract. Esses temporários ficam na
pasta ``tmp`` do próprio job (:meth:`Armazenamento.caminho_temporario`) e
são apagados junto com ele, inclusive quando o job é encerrado à força. Os
do servidor (o OCR da exportação) ficam em ``tmp`` no diretório base
(:meth:`Armazenamento.pasta_temporaria_do_servidor`), esvaziada a cada
subida e apagada no desligamento.

**Prazo (Fase 20).** ``expira_em`` nasce em upload + TTL e é renovado a
cada acesso a um job PRONTO (:meth:`Armazenamento.renovar`), até o teto
``expira_no_maximo_em``, fixado no upload. Um job que está sendo exportado
(:meth:`Armazenamento.em_uso`) não é apagado por vencimento, nem pela
varredura nem pela leitura: a exportação termina, e o job some logo depois.

**Limitação aceita.** Não há bloqueio entre processos. Escritas são atômicas
(arquivo temporário + ``os.replace``), então nunca se lê um JSON parcial, mas
duas escritas simultâneas no mesmo job — que só aconteceriam se o mesmo
``job_id`` fosse processado duas vezes — resolvem por última-a-escrever. Para
uma ferramenta interna, em que cada job é enfileirado uma vez, é suficiente.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import shutil
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import BinaryIO

from pydantic import BaseModel, ValidationError

from ..pdf.extract import DocumentExtraction
from ..pdf.serializacao import ExtracaoInvalida, de_bytes, para_bytes
from .schemas import JobResponse, JobStatus, PaginaResponse

__all__ = [
    "Armazenamento",
    "ErroLimpeza",
    "esta_em_uso",
    "job_id_valido",
    "novo_job_id",
]

_log = logging.getLogger(__name__)

_NOME_PDF = "original.pdf"
_NOME_ESTADO = "estado.json"
_NOME_RESULTADO = "resultado.json"
_NOME_REDIGIDO = "redigido.pdf"
_NOME_TOTAL_PAGINAS = "paginas.txt"
_NOME_TEMPORARIOS = "tmp"
_NOME_EXTRACAO = "extracao.json.gz"

#: Renovar o prazo só quando ele andaria pelo menos isto: a interface
#: consulta o job várias vezes por minuto, e cada renovação reescreve o
#: ``estado.json``.
_PASSO_MINIMO_RENOVACAO = timedelta(seconds=60)

#: Jobs sendo exportados agora, neste processo (o servidor). Ver
#: :meth:`Armazenamento.em_uso`. É do processo, e não da instância, porque o
#: servidor cria um ``Armazenamento`` novo em vários lugares (varredura,
#: descarte) e todos precisam ver a mesma marca.
_EM_USO: set[str] = set()
_TRAVA_EM_USO = threading.Lock()

#: Tentativas de `shutil.rmtree` antes de desistir e levantar erro. Ver
#: :func:`_remover_com_retentativa` — existe por causa de uma falha real e
#: intermitente no Windows, documentada no DECISOES.md (Fase 3, item 11).
_TENTATIVAS_REMOCAO = 5
_INTERVALO_RETENTATIVA_SEGUNDOS = 0.1

#: Tentativas de ``os.replace`` na escrita atômica. No Windows a troca falha
#: com ``PermissionError`` se outro processo estiver lendo o arquivo naquele
#: instante — o servidor lê ``estado.json`` a cada consulta de estado enquanto
#: o processo filho o reescreve (DECISOES.md, Fase 10). A leitura dura
#: milissegundos; a mesma janela da remoção sobra.
_TENTATIVAS_GRAVACAO = 5

#: Pedaço da cópia do upload para o diretório do job.
_PEDACO_COPIA = 1024 * 1024


def _ler_com_retentativa(arquivo: Path) -> str | None:
    """Lê o texto; ``None`` se o arquivo não existe.

    O lado da leitura da mesma corrida de :func:`Armazenamento._gravar`: no
    Windows, abrir ``estado.json`` no instante exato do ``os.replace`` do
    processo filho dá ``PermissionError`` (visto no PC do Gabriel em
    11/12/2026, no teste de tempo limite). A janela é de milissegundos; as
    mesmas tentativas da gravação sobram. Esgotadas, o erro sobe.
    """
    for tentativa in range(_TENTATIVAS_GRAVACAO):
        if tentativa:
            time.sleep(_INTERVALO_RETENTATIVA_SEGUNDOS)
        try:
            return arquivo.read_text(encoding="utf-8")
        except (FileNotFoundError, NotADirectoryError):
            return None
        except PermissionError:
            if tentativa == _TENTATIVAS_GRAVACAO - 1:
                raise
    return None


class ErroLimpeza(RuntimeError):
    """O diretório de um job não pôde ser apagado do disco.

    Levantado por :meth:`Armazenamento.remover` quando o diretório ainda
    existe depois de todas as tentativas. Quem chama decide o que fazer —
    esta exceção não decide sozinha se o dado pessoal retido é aceitável.
    """


def _remover_com_retentativa(diretorio: Path) -> None:
    """Apaga ``diretorio``, tentando de novo antes de desistir.

    **Por que retentativa, e não uma tentativa só com ``ignore_errors``.** No
    Windows, ``shutil.rmtree`` pode falhar mesmo que nosso código já tenha
    fechado todo arquivo que abriu (via ``with``/``finally``, como em
    ``pymupdf.open`` e no ``anyio.open_file`` do ``FileResponse``): o SO leva
    um instante a mais para liberar o lock depois do ``close()`` — e um
    antivírus ou indexador que tenha aberto o arquivo para escanear pode
    segurá-lo por mais um punhado de milissegundos. ``ignore_errors=True``
    mascarava exatamente isso: a função devolvia como se tivesse apagado, e o
    diretório ficava para trás, calado. Reproduzido de forma determinística:
    ver ``tests/test_api.py::test_remocao_sobrevive_a_handle_momentaneamente_aberto``.

    Poucas tentativas curtas resolvem essa folga. Se depois delas o
    diretório ainda existe, o erro sobe — não é mais aceitável engolir uma
    falha de uma operação cuja função é garantir não-retenção de dado
    pessoal.
    """
    ultimo_erro: OSError | None = None
    for tentativa in range(_TENTATIVAS_REMOCAO):
        if tentativa:
            time.sleep(_INTERVALO_RETENTATIVA_SEGUNDOS)
        try:
            shutil.rmtree(diretorio)
        except FileNotFoundError:
            return  # outra thread/processo já apagou; o objetivo foi atingido
        except OSError as erro:
            ultimo_erro = erro
            continue
        else:
            return
    raise ErroLimpeza(
        f"nao consegui apagar {diretorio} apos {_TENTATIVAS_REMOCAO} tentativas"
    ) from ultimo_erro


#: ``job_id`` só existe na forma que :func:`novo_job_id` produz. A validação
#: não é cosmética: o id vira nome de diretório, e aceitar ``..`` ou barra
#: transformaria ``GET /documentos/{job_id}`` em leitura de caminho arbitrário.
_PADRAO_JOB_ID = re.compile(r"\A[0-9a-f]{32}\Z")


def esta_em_uso(job_id: str) -> bool:
    """Se o job está sendo exportado agora (:meth:`Armazenamento.em_uso`)."""
    with _TRAVA_EM_USO:
        return job_id in _EM_USO


def novo_job_id() -> str:
    return uuid.uuid4().hex


def job_id_valido(job_id: str) -> bool:
    return _PADRAO_JOB_ID.match(job_id) is not None


class _Resultado(BaseModel):
    """Envelope do ``resultado.json`` — só existe para o Pydantic ter raiz."""

    paginas: list[PaginaResponse]


class Armazenamento:
    """Os jobs sob um diretório base. Um subdiretório por job."""

    def __init__(self, diretorio_base: Path) -> None:
        self._base = Path(diretorio_base)

    @property
    def base(self) -> Path:
        return self._base

    # ------------------------------------------------------------------ #
    # caminhos
    # ------------------------------------------------------------------ #

    def _diretorio(self, job_id: str) -> Path:
        if not job_id_valido(job_id):
            raise ValueError(f"job_id invalido: {job_id!r}")
        return self._base / job_id

    def caminho_pdf(self, job_id: str) -> Path:
        """Onde está o PDF original. Não garante que exista."""
        return self._diretorio(job_id) / _NOME_PDF

    def caminho_redigido(self, job_id: str) -> Path:
        """Onde o PDF exportado (Fase 4) deve ser gravado. Não garante que exista."""
        return self._diretorio(job_id) / _NOME_REDIGIDO

    def caminho_extracao(self, job_id: str) -> Path:
        """Onde fica a extração gravada pelo job (Fase 20). Não garante que exista."""
        return self._diretorio(job_id) / _NOME_EXTRACAO

    def caminho_temporario(self, job_id: str) -> Path:
        """A pasta dos temporários do OCR do job. Morre com o job."""
        return self._diretorio(job_id) / _NOME_TEMPORARIOS

    def pasta_temporaria_do_servidor(self) -> Path:
        """A pasta dos temporários do próprio servidor (OCR da exportação).

        Fica no diretório base, ao lado dos jobs, e não é um job: o nome não
        tem a forma de ``job_id``, então purga, varredura e descarte a
        ignoram. Quem sobe o servidor a esvazia, e o desligamento a apaga
        (:meth:`limpar_pasta_temporaria_do_servidor`).
        """
        return self._base / _NOME_TEMPORARIOS

    def limpar_pasta_temporaria_do_servidor(self, *, recriar: bool = True) -> Path:
        """Apaga a pasta temporária do servidor e, com ``recriar``, a refaz vazia.

        O que estiver ali é resto de uma exportação interrompida — imagem de
        página e texto de OCR. A subida a recria; o desligamento só apaga.
        Levanta :class:`ErroLimpeza` se não sair.
        """
        pasta = self.pasta_temporaria_do_servidor()
        if pasta.exists():
            _remover_com_retentativa(pasta)
        if recriar:
            pasta.mkdir(parents=True, exist_ok=True, mode=0o700)
        return pasta

    def existe(self, job_id: str) -> bool:
        return (
            job_id_valido(job_id) and (self._diretorio(job_id) / _NOME_ESTADO).is_file()
        )

    # ------------------------------------------------------------------ #
    # escrita
    # ------------------------------------------------------------------ #

    def criar(
        self,
        job_id: str,
        pdf: bytes | BinaryIO,
        ttl_segundos: int,
        ttl_maximo_segundos: int | None = None,
    ) -> JobResponse:
        """Grava o PDF e o estado inicial, e devolve o JobResponse de RECEBIDO.

        ``pdf`` pode ser um arquivo aberto (o temporário do upload): ele é
        copiado em pedaços, sem nunca estar inteiro na memória.

        ``ttl_maximo_segundos`` fixa o teto do prazo, contado daqui; sem ele,
        o teto é o próprio ``expira_em`` e o prazo nunca é renovado.
        """
        diretorio = self._diretorio(job_id)
        # 0o700: no Linux ninguem alem do dono le o PDF. No Windows o modo e
        # ignorado — la a protecao e o ACL da pasta do perfil do usuario.
        diretorio.mkdir(parents=True, exist_ok=False, mode=0o700)
        if isinstance(pdf, bytes):
            (diretorio / _NOME_PDF).write_bytes(pdf)
        else:
            with (diretorio / _NOME_PDF).open("wb") as destino:
                shutil.copyfileobj(pdf, destino, _PEDACO_COPIA)
        agora = datetime.now(UTC)
        expira_em = agora + timedelta(seconds=ttl_segundos)
        teto = (
            expira_em
            if ttl_maximo_segundos is None
            else max(expira_em, agora + timedelta(seconds=ttl_maximo_segundos))
        )
        estado = JobResponse(
            id=job_id,
            status=JobStatus.RECEBIDO,
            progresso=0.0,
            expira_em=expira_em,
            expira_no_maximo_em=teto,
        )
        self.escrever_estado(estado)
        return estado

    def escrever_estado(self, estado: JobResponse) -> None:
        """Persiste o estado SEM as páginas — o resultado tem arquivo próprio."""
        sem_paginas = estado.model_copy(update={"paginas": None})
        self._gravar(
            self._diretorio(estado.id) / _NOME_ESTADO, sem_paginas.model_dump_json()
        )

    def escrever_resultado(self, job_id: str, paginas: list[PaginaResponse]) -> None:
        self._gravar(
            self._diretorio(job_id) / _NOME_RESULTADO,
            _Resultado(paginas=paginas).model_dump_json(),
        )

    def escrever_total_paginas(self, job_id: str, total: int) -> None:
        """Quantas páginas o PDF do job tem — só o número.

        Gravado pelo processo filho assim que abre o PDF; lido pelo executor,
        que não abre PDF nenhum, para dimensionar o tempo limite do job.
        """
        self._gravar(self._diretorio(job_id) / _NOME_TOTAL_PAGINAS, str(total))

    def escrever_extracao(self, job_id: str, documento: DocumentExtraction) -> None:
        """Grava a extração do job, amarrada ao ``original.pdf`` pelo hash.

        Escrita atômica, como as demais: a exportação nunca lê um arquivo
        pela metade.
        """
        dados = para_bytes(documento, sha256_original=self._sha256_original(job_id))
        self._gravar(self.caminho_extracao(job_id), dados)

    def ler_extracao(self, job_id: str) -> DocumentExtraction | None:
        """A extração gravada pelo job, ou ``None`` se não há uma utilizável.

        ``None`` quando o arquivo não existe, não pode ser lido, é de outro
        formato ou não corresponde ao ``original.pdf`` de agora. Quem chama
        extrai de novo do PDF; o motivo vai para o log, sem conteúdo.
        """
        arquivo = self.caminho_extracao(job_id)
        try:
            dados = arquivo.read_bytes()
            return de_bytes(dados, sha256_original=self._sha256_original(job_id))
        except FileNotFoundError:
            _log.warning("job %s sem extracao gravada; extraindo de novo", job_id)
        except (OSError, ExtracaoInvalida) as erro:
            _log.warning(
                "extracao gravada do job %s descartada (%s); extraindo de novo",
                job_id,
                erro if isinstance(erro, ExtracaoInvalida) else type(erro).__name__,
            )
        return None

    def _sha256_original(self, job_id: str) -> str:
        resumo = hashlib.sha256()
        with self.caminho_pdf(job_id).open("rb") as pdf:
            for pedaco in iter(lambda: pdf.read(_PEDACO_COPIA), b""):
                resumo.update(pedaco)
        return resumo.hexdigest()

    @staticmethod
    def _gravar(destino: Path, conteudo: str | bytes) -> None:
        """Escrita atômica: ninguém lê um JSON pela metade.

        Se ``destino`` estiver aberto por um leitor (só acontece no Windows),
        a troca é tentada de novo algumas vezes. Esgotadas as tentativas, o
        ``PermissionError`` sobe, o ``destino`` antigo fica intacto e o
        temporário é apagado.
        """
        temporario = destino.with_suffix(destino.suffix + ".tmp")
        if isinstance(conteudo, bytes):
            temporario.write_bytes(conteudo)
        else:
            temporario.write_text(conteudo, encoding="utf-8")
        for tentativa in range(_TENTATIVAS_GRAVACAO):
            if tentativa:
                time.sleep(_INTERVALO_RETENTATIVA_SEGUNDOS)
            try:
                os.replace(temporario, destino)
            except PermissionError:
                if tentativa == _TENTATIVAS_GRAVACAO - 1:
                    temporario.unlink(missing_ok=True)
                    raise
            else:
                return

    # ------------------------------------------------------------------ #
    # leitura
    # ------------------------------------------------------------------ #

    def ler_estado(self, job_id: str) -> JobResponse | None:
        """O estado cru, sem páginas e sem checar expiração."""
        if not job_id_valido(job_id):
            return None
        arquivo = self._diretorio(job_id) / _NOME_ESTADO
        bruto = _ler_com_retentativa(arquivo)
        if bruto is None:
            return None
        try:
            return JobResponse.model_validate_json(bruto)
        except ValidationError:
            # Estado corrompido e job perdido, nao job travado: some com ele
            # em vez de devolver 500 para sempre.
            self._remover_ignorando_falha(job_id, motivo="estado corrompido")
            return None

    def obter(self, job_id: str) -> JobResponse | None:
        """O job completo, ou ``None`` se não existe **ou já expirou**.

        Um job vencido é destruído aqui, na leitura. É a rede de segurança que
        torna a expiração independente da varredura periódica do servidor:
        nada vencido é servido, mesmo que ninguém o tenha varrido ainda.
        """
        estado = self.ler_estado(job_id)
        if estado is None:
            return None
        if estado.expira_em <= datetime.now(UTC) and not esta_em_uso(job_id):
            self._remover_ignorando_falha(job_id, motivo="job vencido")
            return None
        if estado.status is not JobStatus.PRONTO:
            return estado
        return estado.model_copy(update={"paginas": self._ler_resultado(job_id)})

    def renovar(self, job_id: str, ttl_segundos: int) -> JobResponse | None:
        """Empurra ``expira_em`` para agora + ``ttl_segundos``, até o teto.

        É o que impede o revisor que demora de perder o trabalho (A08): cada
        acesso da interface a um job PRONTO conta como atividade. O teto
        (``expira_no_maximo_em``, fixado no upload) continua valendo, para
        nenhum documento ficar no disco indefinidamente.

        Só renova job PRONTO. Antes disso o processo do job ainda está
        reescrevendo o ``estado.json``, e uma gravação daqui poderia apagar o
        progresso ou o PRONTO que ele acabou de gravar. Também não regrava se
        o prazo andaria menos de um minuto.

        Devolve o estado como ficou, ou ``None`` se o job não existe. Uma
        gravação que falha (``estado.json`` ocupado no Windows) não é erro: o
        prazo fica como estava, e o próximo acesso tenta de novo.
        """
        estado = self.ler_estado(job_id)
        if estado is None:
            return None
        teto = estado.expira_no_maximo_em
        if estado.status is not JobStatus.PRONTO or teto is None:
            return estado
        novo = min(datetime.now(UTC) + timedelta(seconds=ttl_segundos), teto)
        if novo - estado.expira_em < _PASSO_MINIMO_RENOVACAO:
            return estado
        renovado = estado.model_copy(update={"expira_em": novo})
        try:
            self.escrever_estado(renovado)
        except PermissionError:
            _log.warning("prazo do job %s nao renovado: estado.json ocupado", job_id)
            return estado
        return renovado

    @staticmethod
    def reservar(job_id: str) -> bool:
        """Marca o job como em exportação. ``False`` se já estava marcado.

        É a trava que impede duas exportações do mesmo job ao mesmo tempo
        (A28). Enquanto marcado, nem a leitura de um job vencido nem a
        varredura o apagam (A08): apagar o diretório no meio da exportação
        faria ela falhar, e no Windows a remoção nem sairia, com o PDF
        aberto. Quem reservou chama :meth:`liberar`, sempre.
        """
        with _TRAVA_EM_USO:
            if job_id in _EM_USO:
                return False
            _EM_USO.add(job_id)
            return True

    @staticmethod
    def liberar(job_id: str) -> None:
        """Desfaz :meth:`reservar`. Não faz nada se o job não estava marcado."""
        with _TRAVA_EM_USO:
            _EM_USO.discard(job_id)

    @contextlib.contextmanager
    def em_uso(self, job_id: str) -> Iterator[bool]:
        """:meth:`reservar` durante o bloco; ``False`` se já estava reservado."""
        livre = self.reservar(job_id)
        try:
            yield livre
        finally:
            if livre:
                self.liberar(job_id)

    def ler_total_paginas(self, job_id: str) -> int | None:
        """O que :meth:`escrever_total_paginas` gravou, ou ``None``.

        ``None`` também para o que não deu para ler agora (job apagado,
        arquivo ainda não gravado, leitura concorrente no Windows): quem
        pergunta tenta de novo depois.
        """
        if not job_id_valido(job_id):
            return None
        try:
            bruto = (self._diretorio(job_id) / _NOME_TOTAL_PAGINAS).read_text(
                encoding="utf-8"
            )
            total = int(bruto)
        except (OSError, ValueError):
            return None
        return total if total >= 0 else None

    def _ler_resultado(self, job_id: str) -> list[PaginaResponse]:
        arquivo = self._diretorio(job_id) / _NOME_RESULTADO
        try:
            bruto = arquivo.read_text(encoding="utf-8")
        except (FileNotFoundError, NotADirectoryError):
            return []
        return _Resultado.model_validate_json(bruto).paginas

    # ------------------------------------------------------------------ #
    # destruição
    # ------------------------------------------------------------------ #

    def remover(self, job_id: str) -> bool:
        """Apaga o diretório do job inteiro. ``False`` se não havia nada.

        Vale para os três caminhos de fim de vida — DELETE explícito, TTL
        vencido e varredura —, porque os três querem a mesma coisa: nenhum
        resto em disco.

        Levanta :class:`ErroLimpeza` se o diretório existia mas não pôde ser
        apagado (ver :func:`_remover_com_retentativa`) — não devolve ``False``
        nesse caso, porque ``False`` aqui já significa "não havia nada", e os
        dois são situações diferentes para quem chama.
        """
        if not job_id_valido(job_id):
            return False
        diretorio = self._diretorio(job_id)
        if not diretorio.is_dir():
            return False
        _remover_com_retentativa(diretorio)
        return True

    def _remover_ignorando_falha(self, job_id: str, *, motivo: str) -> None:
        """Remove o job por uma via que já decidiu que ele está logicamente morto.

        Usado por :meth:`ler_estado` (estado corrompido) e :meth:`obter` (TTL
        vencido): nos dois casos a resposta a quem pergunta é a mesma — o job
        não existe — esteja a limpeza física do disco ok ou não. Mas a falha
        de limpeza em si nunca é silenciosa: vira log crítico, porque significa
        dado pessoal potencialmente retido em disco além do prometido. Quem
        varre o log tem no ``job_id`` e no ``motivo`` o suficiente para agir.
        """
        try:
            self.remover(job_id)
        except ErroLimpeza:
            _log.critical(
                "falha ao apagar job %s do disco (%s); dado pessoal pode ter"
                " ficado retido alem do TTL prometido",
                job_id,
                motivo,
                exc_info=True,
            )

    def purgar_expirados(self) -> list[str]:
        """Remove todo job já vencido e devolve os ids removidos.

        Um job cuja remoção física falhou não entra em ``removidos`` — ele
        continua no disco e será tentado de novo na próxima varredura, ou no
        próximo acesso via :meth:`obter`. A falha em si é logada como crítica,
        nunca engolida.
        """
        if not self._base.is_dir():
            return []
        agora = datetime.now(UTC)
        removidos: list[str] = []
        for diretorio in sorted(self._base.iterdir()):
            if not diretorio.is_dir() or not job_id_valido(diretorio.name):
                continue
            estado = self.ler_estado(diretorio.name)
            if estado is not None and estado.expira_em > agora:
                continue
            if esta_em_uso(diretorio.name):
                continue  # vencido, mas sendo exportado: sai logo depois
            try:
                if self.remover(diretorio.name):
                    removidos.append(diretorio.name)
            except ErroLimpeza:
                _log.critical(
                    "purgar_expirados: falha ao apagar job %s do disco; dado"
                    " pessoal pode ter ficado retido alem do TTL prometido",
                    diretorio.name,
                    exc_info=True,
                )
        return removidos

    def remover_todos(self) -> tuple[list[str], list[str]]:
        """Remove todo job, vencido ou não. Devolve ``(removidos, falhas)``.

        É o desligamento limpo do servidor (``redator.api.app``): nenhum
        documento em revisão sobrevive a ele. Usa a mesma retentativa de
        :meth:`remover`; um job que mesmo assim não sai do disco vai para
        ``falhas``, e quem chama decide como registrar. Não loga nada aqui.
        """
        if not self._base.is_dir():
            return [], []
        removidos: list[str] = []
        falhas: list[str] = []
        for diretorio in sorted(self._base.iterdir()):
            if not diretorio.is_dir() or not job_id_valido(diretorio.name):
                continue
            try:
                if self.remover(diretorio.name):
                    removidos.append(diretorio.name)
            except ErroLimpeza:
                falhas.append(diretorio.name)
        return removidos, falhas
