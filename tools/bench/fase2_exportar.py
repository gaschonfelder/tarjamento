"""Fase 18: exporta um PDF pela API e grava a assinatura do resultado.

Serve à regra de ouro da Fase 18: um PDF sem nota, marcador, miniatura nem
página girada tem de sair da exportação igual ao de antes (mesmo texto,
mesmas páginas renderizadas, mesmos objetos). Roda o ciclo inteiro pela API
(upload, processamento, decisões, exportação), com a decisão sugerida para
cada entidade e uma tarja manual na página 0, e grava:

- o veredito (200 ou 500) e as origens dos vazamentos, só contadas;
- o tempo do job e o da exportação, separados (Fase 20);
- por página, o hash do texto extraído e o da página renderizada;
- a contagem de objetos por ``/Type``/``/Subtype`` e o hash dos bytes antes
  do ``trailer`` (o ``/ID`` muda a cada save, até no mesmo código).

Nada do conteúdo vai para a saída: só hashes e contagens. Para PDF real,
use ``--so-veredito``, que nem os hashes grava.

Uso (na raiz do repositório)::

    .venv\\Scripts\\python.exe tools\\bench\\fase2_exportar.py <pdf> <saida.json> [--codigo <src>]
    .venv\\Scripts\\python.exe tools\\bench\\fase2_exportar.py <pdf> --so-veredito
    .venv\\Scripts\\python.exe tools\\bench\\fase2_exportar.py --comparar antes.json depois.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import shutil
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

#: A tarja manual da página 0: a mesma área de ``bench_pipeline.py``.
TARJA_MANUAL = [100.0, 700.0, 200.0, 720.0]

#: Página e xref saem do detalhe do vazamento: conta-se o tipo, não o lugar.
_SEM_NUMEROS = re.compile(r"\d+")


def _hash(dados: bytes) -> str:
    return hashlib.sha256(dados).hexdigest()[:16]


def _assinatura(caminho: Path) -> dict[str, Any]:
    import pymupdf

    bruto = caminho.read_bytes()
    with pymupdf.open(caminho) as documento:
        paginas = [
            {
                "texto": _hash(pagina.get_text().encode("utf-8")),
                "render": _hash(bytes(pagina.get_pixmap(dpi=40).samples)),
            }
            for pagina in documento
        ]
        objetos: Counter[str] = Counter()
        for xref in range(1, documento.xref_length()):
            if documento.xref_object(xref) in ("", "null"):
                continue
            tipo = documento.xref_get_key(xref, "Type")[1]
            subtipo = documento.xref_get_key(xref, "Subtype")[1]
            objetos[f"{tipo}|{subtipo}"] += 1
        trailer = sorted(k for k in documento.xref_get_keys(-1) if k != "ID")
    return {
        "paginas": paginas,
        "objetos": dict(sorted(objetos.items())),
        "chaves_do_trailer": trailer,
        "hash_antes_do_trailer": _hash(bruto[: bruto.rindex(b"trailer")]),
    }


def _exportar(pdf: Path, saida_pdf: Path, tarja_manual: bool) -> dict[str, Any]:
    from fastapi.testclient import TestClient

    from redator.api.acesso import Acesso
    from redator.api.app import criar_app
    from redator.api.config import Config
    from redator.api.jobs import processar_documento

    class _Sincrono:
        def __init__(self, config: Config) -> None:
            self._config = config

        def iniciar(self) -> None:
            pass

        def submeter(self, job_id: str) -> None:
            processar_documento(job_id, self._config)

        def encerrar(self) -> None:
            pass

    base = Path(tempfile.mkdtemp(prefix="redator_fase2_exportar_"))
    resultado: dict[str, Any] = {}
    try:
        config = Config(diretorio_base=base, ttl_segundos=7200)
        aplicacao = criar_app(config, _Sincrono(config), acesso=Acesso())
        inicio = time.perf_counter()
        with TestClient(aplicacao, client=("127.0.0.1", 50000)) as cliente:
            envio = cliente.post(
                "/api/documentos",
                files={
                    "arquivo": ("documento.pdf", pdf.read_bytes(), "application/pdf")
                },
            )
            job_id = envio.json()["id"]
            corpo = cliente.get(f"/api/documentos/{job_id}").json()
            resultado["job"] = corpo["status"]
            if corpo["status"] != "pronto":
                resultado["erro_do_job"] = corpo.get("erro")
                return resultado
            decisoes = [
                {
                    "entidade_id": entidade["id"],
                    "pagina": pagina["numero"],
                    "acao": entidade.get("acao_sugerida", "TARJAR"),
                }
                for pagina in corpo["paginas"]
                for entidade in pagina["entidades"]
            ]
            resultado["entidades"] = len(decisoes)
            resultado["tempo_job_s"] = round(time.perf_counter() - inicio, 1)
            if tarja_manual:
                decisoes.append(
                    {
                        "entidade_id": "manual-fase2",
                        "pagina": 0,
                        "acao": "TARJAR",
                        "bboxes": [TARJA_MANUAL],
                    }
                )
            inicio_exportacao = time.perf_counter()
            resposta = cliente.post(
                f"/api/documentos/{job_id}/exportar", json={"decisoes": decisoes}
            )
            resultado["tempo_exportacao_s"] = round(
                time.perf_counter() - inicio_exportacao, 1
            )
            resultado["tempo_s"] = round(time.perf_counter() - inicio, 1)
            resultado["status_exportacao"] = resposta.status_code
            if resposta.status_code == 200:
                saida_pdf.write_bytes(resposta.content)
                resultado["vazamentos"] = {}
            else:
                # Reprovado: o redigido fica no job, para inspeção.
                shutil.copyfile(base / job_id / "redigido.pdf", saida_pdf)
                vazamentos = resposta.json()["detail"]["vazamentos"]
                resultado["vazamentos"] = dict(
                    Counter(
                        v["origem"] + ": " + _SEM_NUMEROS.sub("#", v["detalhe"])
                        for v in vazamentos
                    )
                )
    finally:
        shutil.rmtree(base, ignore_errors=True)
    return resultado


def _comparar(antes: Path, depois: Path) -> None:
    a = json.loads(antes.read_text(encoding="utf-8"))
    b = json.loads(depois.read_text(encoding="utf-8"))

    def linha(nome: str, igual: bool, detalhe: str = "") -> None:
        print(f"{'IGUAL    ' if igual else 'DIFERENTE'} {nome}{detalhe}")

    linha(
        "status da exportacao",
        a["status_exportacao"] == b["status_exportacao"],
        f" ({a['status_exportacao']} x {b['status_exportacao']})",
    )
    linha("vazamentos", a["vazamentos"] == b["vazamentos"])
    if a["vazamentos"] != b["vazamentos"]:
        for chave in sorted(set(a["vazamentos"]) | set(b["vazamentos"])):
            print(
                f"    {chave}: {a['vazamentos'].get(chave, 0)} x {b['vazamentos'].get(chave, 0)}"
            )
    for campo in ("texto", "render"):
        iguais = sum(
            1
            for x, y in zip(a["paginas"], b["paginas"], strict=False)
            if x[campo] == y[campo]
        )
        total = max(len(a["paginas"]), len(b["paginas"]))
        linha(f"{campo} por pagina", iguais == total, f" ({iguais}/{total})")
    linha("objetos por tipo", a["objetos"] == b["objetos"])
    if a["objetos"] != b["objetos"]:
        for chave in sorted(set(a["objetos"]) | set(b["objetos"])):
            if a["objetos"].get(chave) != b["objetos"].get(chave):
                print(
                    f"    {chave}: {a['objetos'].get(chave, 0)} x {b['objetos'].get(chave, 0)}"
                )
    linha(
        "chaves do trailer (sem /ID)", a["chaves_do_trailer"] == b["chaves_do_trailer"]
    )
    linha(
        "bytes antes do trailer",
        a["hash_antes_do_trailer"] == b["hash_antes_do_trailer"],
    )
    for campo in ("tempo_job_s", "tempo_exportacao_s"):
        if campo in a and campo in b:
            print(f"TEMPO     {campo}: {a[campo]} s x {b[campo]} s")


def main() -> None:
    argumentos = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    argumentos.add_argument("pdf", type=Path, nargs="?")
    argumentos.add_argument("saida", type=Path, nargs="?")
    argumentos.add_argument("--codigo", type=Path, default=None)
    argumentos.add_argument("--sem-tarja-manual", action="store_true")
    argumentos.add_argument(
        "--so-veredito",
        action="store_true",
        help="para PDF real: imprime só aprovado/reprovado e as origens contadas",
    )
    argumentos.add_argument("--comparar", type=Path, nargs=2, default=None)
    opcoes = argumentos.parse_args()

    if opcoes.comparar:
        _comparar(*opcoes.comparar)
        return
    if opcoes.codigo is not None:
        sys.path.insert(0, str(opcoes.codigo.resolve()))
    logging.disable(logging.CRITICAL)  # o log da API cita o job; aqui não importa

    import redator

    with tempfile.TemporaryDirectory(prefix="redator_fase2_pdf_") as pasta:
        saida_pdf = Path(pasta) / "exportado.pdf"
        try:
            resultado = _exportar(opcoes.pdf, saida_pdf, not opcoes.sem_tarja_manual)
        except Exception as erro:  # noqa: BLE001 — só o tipo, nunca a mensagem
            print(f"FALHOU ({type(erro).__name__})")
            return
        if opcoes.so_veredito:
            status = resultado.get("status_exportacao")
            veredito = (
                ("APROVADO" if status == 200 else f"REPROVADO ({status})")
                if status
                else f"JOB {resultado.get('job')}"
            )
            print(veredito)
            origens = Counter(
                chave.split(":")[0] for chave in resultado.get("vazamentos", {})
            )
            for origem, quantos in sorted(origens.items()):
                print(f"  {origem}: {quantos} tipo(s) de vazamento")
            return
        if saida_pdf.exists():
            resultado.update(_assinatura(saida_pdf))
    resultado["codigo"] = str(Path(redator.__file__).parent)
    resultado["pdf"] = opcoes.pdf.name
    opcoes.saida.write_text(
        json.dumps(resultado, indent=1, ensure_ascii=False), encoding="utf-8"
    )
    print(
        json.dumps(
            {k: v for k, v in resultado.items() if k not in ("paginas", "objetos")},
            indent=1,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
