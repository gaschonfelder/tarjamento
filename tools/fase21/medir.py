"""Fase 21: mede a deteccao antes e depois de cada mudanca. Nao altera o projeto.

Tres medidas, todas com dados sinteticos:

1. Golden set (tests/fixtures/textos): VP, FN e FP por tipo.
2. Gabarito de OCR: o digitalizado_70.pdf foi rasterizado do digital_70.pdf,
   entao o que o detector acha no texto nativo da pagina n e o que deveria
   achar no OCR da mesma pagina. O OCR e caro e nao muda com os detectores,
   entao o texto vai para um cache em JSON na primeira rodada.
3. Sonda: casos curtos de falso negativo (A09, A12, A14) e de falso positivo
   (A13), mais 2000 chaves de NF-e e 2000 linhas digitaveis aleatorias.

Uso:
    uv run python tools/fase21/medir.py <pasta_dos_pdfs> <saida.json>

<pasta_dos_pdfs> precisa ter digital_70.pdf e digitalizado_70.pdf
(gerados por tools/bench/gerar_fixtures.py). Sem eles, a medida 2 e pulada.
"""

from __future__ import annotations

import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

from redator.detectors import TODOS_DETECTORES
from redator.pipeline import detect_all

RAIZ = Path(__file__).resolve().parents[2]
TEXTOS = RAIZ / "tests" / "fixtures" / "textos"
D = list(TODOS_DETECTORES)


# ---------------------------------------------------------------- 1. golden set
def ler(p: Path) -> str:
    with p.open(encoding="utf-8", newline="") as f:
        return f.read()


def golden() -> dict:
    tipos_anotados = set()
    for j in TEXTOS.glob("*.json"):
        tipos_anotados |= {a["type"] for a in json.loads(j.read_text("utf-8"))}
    vp: Counter[str] = Counter()
    fn: Counter[str] = Counter()
    fp: Counter[str] = Counter()
    fp_lista: list[str] = []
    fn_lista: list[str] = []
    for txt in sorted(TEXTOS.glob("*.txt")):
        texto = ler(txt)
        negativo = txt.name.startswith("negativo_")
        ach = {
            (e.type.name, e.start, e.end)
            for e in detect_all(texto, D)
            if negativo or e.type.name in tipos_anotados
        }
        js = txt.with_suffix(".json")
        esp = set()
        if js.exists() and not negativo:
            esp = {
                (a["type"], a["start"], a["end"])
                for a in json.loads(js.read_text("utf-8"))
                if a.get("esperado_fase") != 2
            }
        for t, *_ in ach & esp:
            vp[t] += 1
        for t, s, e in esp - ach:
            fn[t] += 1
            fn_lista.append(f"{txt.name} {t} {texto[s:e]!r}")
        for t, s, e in ach - esp:
            fp[t] += 1
            fp_lista.append(f"{txt.name} {t} {texto[s:e]!r}")
    tipos = sorted(set(vp) | set(fn) | set(fp))
    return {
        "por_tipo": {t: {"VP": vp[t], "FN": fn[t], "FP": fp[t]} for t in tipos},
        "falsos_negativos": fn_lista,
        "falsos_positivos": fp_lista,
    }


# ------------------------------------------------------------ 2. gabarito OCR
def chave(e):
    return (e.type.name, re.sub(r"\W", "", e.text).lower())


def _casar_emails(gab: Counter, ach: Counter) -> Counter:
    """E-mail de OCR chega com o "@" trocado por outra letra ("D", "Q").

    Sem o arroba a chave ganha um caractere; conta como o mesmo e-mail se,
    tirando um caractere, as chaves ficam iguais.
    """
    novo = Counter(ach)
    for tipo, valor in list(ach):
        if tipo != "EMAIL":
            continue
        for g_tipo, g_valor in gab:
            if g_tipo != "EMAIL" or len(valor) - len(g_valor) not in (1, 2):
                continue
            if any(
                valor[:i] + valor[i + len(valor) - len(g_valor) :] == g_valor
                for i in range(len(valor))
            ):
                q = novo.pop((tipo, valor))
                novo[(g_tipo, g_valor)] += q
                break
    return novo


def gabarito_ocr(pasta: Path) -> dict | None:
    digital = pasta / "digital_70.pdf"
    scan = pasta / "digitalizado_70.pdf"
    if not (digital.exists() and scan.exists()):
        return None
    cache = pasta / "ocr_digitalizado_70.json"
    if cache.exists():
        textos_ocr = json.loads(cache.read_text("utf-8"))
    else:
        import pymupdf
        from PIL import Image

        from redator.ocr.scanned import DPI_PADRAO
        from redator.ocr.tesseract_engine import TesseractEngine

        motor = TesseractEngine()
        doc = pymupdf.open(str(scan))
        textos_ocr = []
        for n in range(doc.page_count):
            pix = doc[n].get_pixmap(dpi=DPI_PADRAO, alpha=False)
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            textos_ocr.append(motor.extract_text(img).text)
            print(f"  OCR pagina {n + 1}/{doc.page_count}", file=sys.stderr)
        cache.write_text(json.dumps(textos_ocr, ensure_ascii=False), "utf-8")

    from redator.pdf.extract import extract_pdf

    nativo = extract_pdf(digital)
    total: Counter[str] = Counter()
    achado: Counter[str] = Counter()
    extras: Counter[str] = Counter()
    faltando: list[str] = []
    for n, texto_ocr in enumerate(textos_ocr):
        gab = Counter(chave(e) for e in detect_all(nativo.pages[n].text, D))
        ach = Counter(chave(e) for e in detect_all(texto_ocr, D, origem_ocr=True))
        ach = _casar_emails(gab, ach)
        for k in gab:
            if k not in ach:
                faltando.append(f"p{n + 1} {k[0]} {k[1]}")
        for k, q in gab.items():
            total[k[0]] += q
            achado[k[0]] += min(q, ach.get(k, 0))
        for k, q in ach.items():
            extras[k[0]] += max(0, q - gab.get(k, 0))
    return {
        "paginas": len(textos_ocr),
        "recall_por_tipo": {t: f"{achado[t]}/{total[t]}" for t in sorted(total)},
        "sem_correspondencia_no_gabarito": dict(sorted(extras.items())),
        "faltando": faltando,
    }


# --------------------------------------------------------------------- 3. sonda
# (texto, tipo esperado ou None, origem_ocr, achado da auditoria)
# Todos os numeros sao sinteticos; CPFs com DV valido.
SONDA: list[tuple[str, str | None, bool, str]] = [
    # A12 falsos negativos
    ("RG MG-12.345.678", "RG", False, "A12 RG com UF"),
    ("RG 1.234.567 SSP/SP", "RG", False, "A12 RG com SSP"),
    ("portador do RG nº 12.345.678 SSP/SP", "RG", False, "A12 RG nº + SSP"),
    ("CPF: 529.982.247 - 25", "CPF", True, "A12 CPF OCR espaco no hifen"),
    ("CPF: 529. 982.247-25", "CPF", True, "A12 CPF OCR espaco no ponto"),
    ("CPF: 529.982.247-25", "CPF", True, "controle CPF OCR limpo"),
    ("CPF: 301.402.503-87", "CPF", True, "controle CPF com zeros"),
    ("CPF: 3O1.4O2.5O3-87", "CPF", True, "A12 CPF OCR O no lugar de 0"),
    ("nascido em 3 de marco de 1980", "DATA_NASCIMENTO", False, "A12 DN por extenso"),
    ("data de nascimento: 03/03/80", "DATA_NASCIMENTO", False, "A12 DN ano 2 digitos"),
    ("DN: 03/03/1980", "DATA_NASCIMENTO", False, "A12 DN rotulo DN:"),
    ("CEP 18.045-310", "CEP", False, "A12 CEP antigo"),
    ("diagnostico CID10 F32.1", "CID", False, "A12 CID10 colado"),
    ("telefone (015) 99876-5432", "TELEFONE", False, "A12 telefone DDD 015"),
    ("telefone 3222-1234", "TELEFONE", False, "A12 fixo sem DDD"),
    # A09 e-mail de OCR
    ("e-mail: fulano.ficticioQexemplo.gov.br", "EMAIL", True, "A09 @ lido Q"),
    ("e-mail: fulano.ficticioQ&exemplo.gov.br", "EMAIL", True, "A09 @ lido Q&"),
    ("e-mail: fulano.ficticio©exemplo.gov.br", "EMAIL", True, "A09 @ lido ©"),
    ("e-mail: fulano.ficticio(@exemplo.gov.br", "EMAIL", True, "A09 @ lido (@"),
    (
        "e-mail: fulano.ficticio&exemplo.gov.br",
        "EMAIL",
        True,
        "controle A09 & (ja aceito)",
    ),
    # A14 endereco
    ("residente na Rua das Acacias, nº 184, apto 32", "ENDERECO", False, "A14 rua"),
    ("domiciliado na Av. Brasil, 1500, Centro", "ENDERECO", False, "A14 avenida"),
    ("Travessa Sete, 12", "ENDERECO", False, "A14 travessa"),
    # A13 falsos positivos (esperado: nada)
    ("Matricula 12345678", None, False, "A13 8 digitos = CEP"),
    ("referente a 20260045 e 20260046", None, False, "A13 2x CEP"),
    ("Nota fiscal 11987654321", None, False, "A13 NF = telefone"),
    ("Na conta 2025", None, False, "A13 conta 2025"),
]


def _nfe(rng: random.Random) -> str:
    d = "".join(str(rng.randint(0, 9)) for _ in range(44))
    return " ".join(d[i : i + 4] for i in range(0, 44, 4))


def _boleto(rng: random.Random) -> str:
    d = "".join(str(rng.randint(0, 9)) for _ in range(47))
    return f"{d[:5]}.{d[5:10]} {d[10:15]}.{d[15:21]} {d[21:26]}.{d[26:32]} {d[32]} {d[33:]}"


def sonda() -> dict:
    casos = []
    for texto, esperado, ocr, rotulo in SONDA:
        achados = [
            f"{e.type.name}:{e.text}" for e in detect_all(texto, D, origem_ocr=ocr)
        ]
        tipos = {a.split(":")[0] for a in achados}
        ok = (esperado in tipos) if esperado else not achados
        casos.append({"caso": rotulo, "ok": ok, "achados": achados})
    rng = random.Random(20261211)
    formatos = {}
    for nome, gerar in (("chave_nfe", _nfe), ("linha_boleto", _boleto)):
        c: Counter[str] = Counter()
        for _ in range(2000):
            for t in {e.type.name for e in detect_all(f"Chave {gerar(rng)}", D)}:
                c[t] += 1
        formatos[nome] = dict(sorted(c.items()))
    return {
        "ok": sum(c["ok"] for c in casos),
        "total": len(casos),
        "casos": casos,
        "fp_em_2000_amostras": formatos,
    }


def main() -> None:
    pasta, saida = Path(sys.argv[1]), Path(sys.argv[2])
    r = {"golden": golden(), "ocr": gabarito_ocr(pasta), "sonda": sonda()}
    saida.write_text(json.dumps(r, ensure_ascii=False, indent=2), "utf-8")
    g = r["golden"]["por_tipo"]
    print(
        "GOLDEN",
        {t: f"{v['VP']}/{v['VP'] + v['FN']} fp={v['FP']}" for t, v in g.items()},
    )
    if r["ocr"]:
        print("OCR", r["ocr"]["recall_por_tipo"])
        print("OCR extras", r["ocr"]["sem_correspondencia_no_gabarito"])
    s = r["sonda"]
    print(f"SONDA {s['ok']}/{s['total']}")
    for c in s["casos"]:
        print(f"  {'ok ' if c['ok'] else 'NAO'} {c['caso']:<32} {c['achados']}")
    print("FORMATOS", s["fp_em_2000_amostras"])


if __name__ == "__main__":
    main()
