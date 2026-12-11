"""Diagnóstico de CPF não detectado num PDF, sem expor nenhum dado.

Uso, na pasta do projeto::

    uv run python tools/diagnosticar_pdf.py caminho\\do\\documento.pdf

Extrai o texto como o servidor extrai (camada de texto nativa, a mesma
``redator.pdf.extract_pdf``) e procura todo trecho que "parece um CPF": 11
dígitos em grupos separados por até ``MAX_SEPARADORES`` caracteres que não
são letra nem dígito — pontuação, qualquer espaço, quebra de linha e
caracteres invisíveis (largura zero, hífen suave) inclusive. Para cada um,
imprime SOMENTE:

- página e linha (contadas a partir de 1) e a posição no texto da página;
- a quantidade de dígitos e a forma do trecho, com cada dígito trocado por
  ``#`` e cada separador fora do ASCII imprimível escrito como ``{U+XXXX}``;
- o código Unicode de cada separador;
- se o DV de CPF fecha e se o DV de PIS fecha;
- se o sistema detectou algo ali, com qual tipo, e se cobre o trecho
  inteiro ou só parte dele.

Numa linha de tabela, dois números vizinhos podem render trechos que se
sobrepõem (o fim de um com o começo do outro). Todos são listados, e o que
sobrepõe um anterior vem marcado ``sobrepoe #N``: descartá-lo perderia o CPF
de verdade em ``nº 12 529.982.247-25``.

**Nunca imprime dígito do documento, texto ao redor nem o nome do
arquivo.** Os únicos números da saída são página, linha, posição, contagens e
códigos Unicode. Mensagens de erro também não repetem o caminho, que pode
conter nome de pessoa.

Página sem camada de texto aparece só como contagem: o servidor faria OCR
nela, e este diagnóstico não cobre OCR.
"""

from __future__ import annotations

import argparse
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from redator.detectors import TODOS_DETECTORES
from redator.entities import Entity
from redator.pdf import extract_pdf
from redator.pdf.pipeline import process_pdf
from redator.validators import is_valid_cpf, is_valid_pis

#: Quantos caracteres não alfanuméricos podem separar dois grupos de dígitos
#: do mesmo trecho. Três cobre ``" - "``, quebra de linha com espaço e o vão
#: entre duas células de tabela.
MAX_SEPARADORES = 3

#: Separadores mostrados como estão na forma. Qualquer outro vira {U+XXXX}.
_VISIVEIS = frozenset(".-/ ")


@dataclass(frozen=True)
class Grupo:
    """Uma corrida de dígitos colados e o separador que vem antes dela."""

    inicio: int
    fim: int
    separador_antes: str


@dataclass(frozen=True)
class Candidato:
    pagina: int
    linha: int
    inicio: int
    fim: int
    digitos: str
    separadores: tuple[str, ...]
    forma: str


def _grupos(texto: str) -> list[list[Grupo]]:
    """Os grupos de dígitos, em cadeias que só separadores curtos ligam.

    Letra, ou mais de ``MAX_SEPARADORES`` separadores seguidos, fecha a
    cadeia: ``CPF 1`` e ``1 RG 2`` não emendam números de rótulos diferentes.
    """
    cadeias: list[list[Grupo]] = []
    atual: list[Grupo] = []
    indice = 0
    separador = ""
    while indice < len(texto):
        char = texto[indice]
        if char.isdecimal():
            inicio = indice
            while indice < len(texto) and texto[indice].isdecimal():
                indice += 1
            atual.append(Grupo(inicio, indice, separador))
            separador = ""
            continue
        if char.isalpha() or len(separador) >= MAX_SEPARADORES:
            if atual:
                cadeias.append(atual)
            atual, separador = [], ""
            if char.isalpha():
                indice += 1
                continue
        if atual:
            separador += char
        indice += 1
    if atual:
        cadeias.append(atual)
    return cadeias


def _forma(texto: str) -> str:
    partes = []
    for char in texto:
        if char.isdecimal():
            partes.append("#")
        elif char in _VISIVEIS:
            partes.append(char)
        else:
            partes.append(f"{{U+{ord(char):04X}}}")
    return "".join(partes)


def candidatos(pagina: int, texto: str, tamanhos: set[int]) -> list[Candidato]:
    """Trechos de grupos consecutivos cuja soma de dígitos está em ``tamanhos``.

    A janela anda de grupo em grupo, nunca corta um grupo ao meio: um CNPJ
    (``2+3+3+4+2``) não rende CPF nenhum, e um CPF numa linha de tabela
    seguido de outro número continua sendo achado.
    """
    achados: list[Candidato] = []
    for cadeia in _grupos(texto):
        for primeiro in range(len(cadeia)):
            total = 0
            for ultimo in range(primeiro, len(cadeia)):
                grupo = cadeia[ultimo]
                total += grupo.fim - grupo.inicio
                if total > max(tamanhos):
                    break
                if total not in tamanhos:
                    continue
                inicio, fim = cadeia[primeiro].inicio, grupo.fim
                trecho = texto[inicio:fim]
                achados.append(
                    Candidato(
                        pagina=pagina,
                        linha=texto.count("\n", 0, inicio) + 1,
                        inicio=inicio,
                        fim=fim,
                        digitos="".join(
                            str(unicodedata.decimal(c)) for c in trecho if c.isdecimal()
                        ),
                        separadores=tuple(
                            g.separador_antes for g in cadeia[primeiro + 1 : ultimo + 1]
                        ),
                        forma=_forma(trecho),
                    )
                )
    return achados


def _deteccao(candidato: Candidato, entidades: list[Entity]) -> str:
    """O que o sistema achou sobre o trecho, sem nada do texto achado."""
    sobre = [
        e for e in entidades if e.start < candidato.fim and candidato.inicio < e.end
    ]
    if not sobre:
        return "NAO"
    partes = []
    for entidade in sobre:
        cobre = entidade.start <= candidato.inicio and candidato.fim <= entidade.end
        revisao = ", revisao" if entidade.requires_review else ""
        alcance = "inteiro" if cobre else "parcial"
        partes.append(f"{entidade.type.name} ({alcance}{revisao})")
    return "; ".join(partes)


def _codigos(separador: str) -> str:
    return "+".join(f"U+{ord(c):04X}" for c in separador) or "(colado)"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Diagnostica CPF nao detectado num PDF, sem imprimir dado."
    )
    parser.add_argument("pdf", type=Path, help="o PDF a diagnosticar")
    parser.add_argument(
        "--tamanhos",
        default="11",
        help="quantidades de digitos a procurar, separadas por virgula"
        " (padrao 11; use 10,11,12 para achar CPF com digito a mais ou a menos)",
    )
    args = parser.parse_args(argv)
    tamanhos = {int(t) for t in args.tamanhos.split(",") if t.strip()}

    if not args.pdf.is_file():
        print("arquivo nao encontrado", file=sys.stderr)
        return 2
    try:
        documento = extract_pdf(args.pdf)
        entidades = process_pdf(
            args.pdf, list(TODOS_DETECTORES), extrator=lambda _: documento
        )
    except Exception as erro:  # noqa: BLE001 — a mensagem pode trazer o caminho
        print(f"falha ao ler o PDF ({type(erro).__name__})", file=sys.stderr)
        return 1

    sem_texto = sum(1 for p in documento.pages if not p.text.strip())
    todos = [
        c
        for pagina in documento.pages
        for c in candidatos(pagina.page + 1, pagina.text, tamanhos)
    ]
    print(
        f"paginas: {len(documento.pages)} (sem camada de texto: {sem_texto})"
        f" | trechos que parecem CPF: {len(todos)}"
    )
    for numero, c in enumerate(todos, start=1):
        anteriores = [
            str(n)
            for n, o in enumerate(todos[: numero - 1], start=1)
            if o.pagina == c.pagina and o.inicio < c.fim and c.inicio < o.fim
        ]
        sobrepoe = f" | sobrepoe #{', #'.join(anteriores)}" if anteriores else ""
        print(
            f"#{numero} pagina {c.pagina} linha {c.linha} posicao {c.inicio}"
            f" | {len(c.digitos)} digitos | forma {c.forma}{sobrepoe}"
        )
        print(
            "    separadores: "
            + (" ".join(_codigos(s) for s in c.separadores) or "(nenhum)")
        )
        print(
            f"    DV de CPF fecha: {is_valid_cpf(c.digitos)}"
            f" | DV de PIS fecha: {is_valid_pis(c.digitos)}"
        )
        print(f"    detectado: {_deteccao(c, entidades.get(c.pagina - 1, []))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
