# Medição e prova de equivalência

Scripts de apoio da auditoria (`AUDITORIA.md`) e das Fases 17 e 18 do
`DECISOES.md`. Só usam dados **sintéticos**, com duas exceções:
`fase1_reais.py` e `fase2_exportar.py --so-veredito` leem PDFs reais que você
indicar, e só imprimem contagens e o veredito. Os PDFs gerados ficam fora do
repositório (`*.pdf` está no `.gitignore`).

Rode tudo da raiz do repositório, com `uv run python tools/bench/<script>`.

## Fase 17: OCR paralelo com resultado idêntico

1. **Gerar os PDFs sintéticos** (70 páginas cada, semente fixa):

   ```powershell
   uv run python tools/bench/gerar_fixtures.py C:\algum\lugar\pdfs
   ```

   Saem `digital_70.pdf`, `digitalizado_70.pdf` e `misto_70.pdf`.

2. **Medir um job e gravar a assinatura da saída** (hashes por página de
   `text`, `char_boxes` e `low_confidence_words`, e das entidades; mais
   tempo, memória e progresso):

   ```powershell
   uv run python tools/bench/fase1_job.py C:\...\digitalizado_70.pdf saida_N2.json
   uv run python tools/bench/fase1_job.py C:\...\digitalizado_70.pdf saida_N1.json --workers 1
   ```

   Com `--codigo <pasta>`, importa o `redator` de outra pasta: foi assim que
   a referência foi gerada, com uma cópia do código anterior à Fase 17.

3. **Comparar com a referência**:

   ```powershell
   uv run python tools/bench/fase1_comparar.py referencia.json saida_N1.json saida_N2.json
   ```

   `IDENTICO` em todas as linhas, ou a lista das páginas que divergiram.

4. **PDFs reais**, localmente, sem copiar nem mostrar nada do conteúdo:

   ```powershell
   uv run python tools/bench/fase1_reais.py "C:\caminho\doc1.pdf" "C:\caminho\doc2.pdf"
   uv run python tools/bench/fase1_reais.py "C:\caminho\doc1.pdf" --workers 1,2,4
   ```

   Compara uma cópia fiel do laço de OCR antigo (serial) com o código atual
   e imprime, por documento (numerado, sem nome), as contagens, os tempos e
   `BATEU` ou `NAO BATEU`. Se um documento falhar, sai só o tipo do erro
   (`FALHOU (FileNotFoundError)`, por exemplo), nunca a mensagem, que pode
   conter o caminho.

## Fase 18: vazamentos, temporários e regra de ouro

Todos aceitam `--codigo <pasta src de outra cópia>`, para medir o código
anterior com o mesmo script.

1. **Vetores de vazamento** (gera PDFs sintéticos em `<pasta>`):

   ```powershell
   uv run python tools/bench/bench_vazamentos.py C:\algum\lugar\auditoria
   uv run python tools/bench/fase2_vazamentos.py C:\algum\lugar\fase2
   ```

   O primeiro é o da auditoria (casos A a I; o caso F é a tarja manual em
   página girada). O segundo cobre nota, anotação visual, `FreeText`,
   marcador, miniatura, link, tarja manual nas 4 rotações (texto e imagem,
   pela API) e as mensagens de erro de PDF com problema.

2. **Job morto no meio do OCR** (com o `digitalizado_70.pdf`):

   ```powershell
   uv run python tools/bench/orfao.py C:\...\digitalizado_70.pdf
   uv run python tools/bench/fase2_orfao.py C:\...\digitalizado_70.pdf
   ```

   `orfao.py` é o da auditoria: um filho faz OCR e é encerrado como o
   executor faria. `fase2_orfao.py` usa o executor de verdade, com tempo
   limite curto. Os dois contam `tesseract.exe` vivos e `tess_*` no `%TEMP%`
   e na pasta do job.

3. **Exportação igual à de antes** (assinatura: veredito, hash do texto e da
   renderização por página, objetos por tipo, bytes antes do `trailer`):

   ```powershell
   uv run python tools/bench/fase2_exportar.py C:\...\digital_70.pdf antes.json --codigo C:\copia_antiga\src
   uv run python tools/bench/fase2_exportar.py C:\...\digital_70.pdf depois.json
   uv run python tools/bench/fase2_exportar.py --comparar antes.json depois.json
   ```

   Para um **PDF real**, `--so-veredito` imprime só `APROVADO` ou
   `REPROVADO` e as origens dos vazamentos contadas, sem texto, nomes,
   trechos nem hashes:

   ```powershell
   uv run python tools/bench/fase2_exportar.py "C:\caminho\documento.pdf" --so-veredito
   ```

## Fase 20: exportação sem OCR do original

O mesmo `fase2_exportar.py` agora grava o tempo do job (`tempo_job_s`) e o
da exportação (`tempo_exportacao_s`) separados, e o `--comparar` os
imprime. Com o código da Fase 20, a exportação roda num processo filho, como
no servidor de verdade.

O código antigo roda de uma cópia com **ambiente próprio**. No Windows, o
`--codigo` não é confiável: se a pasta não existir, ou se a instalação
editável do `redator` vier antes no `sys.path`, o script usa o código novo
sem avisar. Confira sempre o campo `codigo` do JSON.

```powershell
git worktree add ..\tarja_antiga <commit antigo>
cd ..\tarja_antiga
uv sync
uv run python ..\ferramenta_tarja\tools\bench\fase2_exportar.py C:\...\digitalizado_70.pdf C:\bench\antes.json
cd ..\ferramenta_tarja
uv run python tools/bench/fase2_exportar.py C:\...\digitalizado_70.pdf C:\bench\depois.json
uv run python tools/bench/fase2_exportar.py --comparar C:\bench\antes.json C:\bench\depois.json
```

O commit `2218f91` (Fase 19) tem um arquivo cujo nome o Windows recusa, e o
`worktree add` falha nele (e o `git archive` também). Em 11/12/2026 a
medição usou o commit `7299e53`, que é a Fase 19 sem esse arquivo; ele não
está em branch nenhuma, então pode sumir do GitHub. Para medir contra
qualquer commit a partir do PR 4, o problema não existe mais.

A regra: veredito, texto e renderização por página, objetos e bytes antes do
`trailer` iguais; só o tempo da exportação muda.

## Scripts da auditoria

Copiados como foram usados na auditoria, só com ajustes de lint (e, em
`bench_vazamentos.py` e `orfao.py`, a escolha automática entre o código
antigo e o novo, para servir aos dois):

- `gerar_fixtures.py`: os 3 PDFs sintéticos;
- `bench_pipeline.py`: tempo por etapa e por página do job (e, com
  `--exportar`, da exportação). Com o OCR paralelo, o tempo por página
  atribuído às etapas de OCR deixa de ser confiável: as páginas se sobrepõem;
- `bench_ocr.py` e `bench_ocr_omp.py`: os experimentos de OCR da seção 2.4
  (threads, `OMP_THREAD_LIMIT`, tons de cinza, BMP, 200 dpi).
