# Auditoria do redator — foco em desempenho

Data: 10/12/2026. Escopo: `src/redator`, `frontend/src`, scripts de inicialização e documentação.
Nenhum arquivo de código foi alterado; este é o único arquivo criado no repositório. Todos os valores citados
são sintéticos: o CPF de exemplo já usado nos testes do projeto, nomes inventados e o domínio `exemplo.gov.br`.

---

## 1. Resumo executivo

1. **O gargalo é o OCR, não a detecção.** Em PDF digitalizado, o `tesseract.exe` responde por 87–89% do job e a extração inteira por 99,4–99,7%; a detecção de dados pessoais fica abaixo de 0,3%.
2. **Há um ganho grande sem mudar o resultado:** com `OMP_THREAD_LIMIT=1` e o OCR das páginas em paralelo (threads), o OCR ficou 2,5–3,3× mais rápido nesta máquina de 4 núcleos, com saída idêntica página a página. No seu PC, 70 páginas digitalizadas devem cair de 1,5–2 min para ~30–50 s.
3. **A exportação refaz o OCR inteiro 3 vezes**, no processo do servidor e sem timeout: leva 3,8× o tempo do job (28,7 min aqui para 70 páginas). Reaproveitar a extração corta 1/3 sem mexer em nenhuma garantia; gravar a extração do job no diretório dele corta 2/3, mas depende da sua decisão.
4. **Bug alto (A01):** a checagem de "restos de CPF" reprova qualquer CPF seguido de número na mesma linha. A exportação falhou com HTTP 500 em 100% das linhas de tabela testadas.
5. **Vazamentos silenciosos, com a verificação aprovando:** a tarja manual em página girada cai fora do alvo; nota, marcador, miniatura e texto escondido pelo CropBox sobrevivem; imagem com menos de 2% da página não passa por OCR; e-mail com "@" lido como "Q" passa.
6. **Privacidade:** em timeout ou desligamento, a imagem da página e o texto do OCR ficam órfãos no `%TEMP%` e o `tesseract.exe` continua rodando. O erro de PDF corrompido devolve o caminho do servidor.
7. **Linha de base:** 1444 testes passaram e 4 foram pulados, cobertura de 95%. O `uv audit` apontou pillow 12.3.0 com 62 avisos (corrigidos na 13.0.0) e certifi com 2. O npm audit não rodou porque esta máquina não tem Node.
8. **Plano:** fase 1 = OCR paralelo e progresso real; fase 2 = exportação sem OCR repetido. Os 4 bugs altos (A01–A04) são pequenos, e recomendo corrigi-los junto com a fase 1.

---

## 2. Medições

### 2.1 Método

- **Máquina:**
  - processador AMD Ryzen 3 3200G (4 núcleos e 4 threads) e **3,4 GB de RAM**, com Windows 11 Pro;
  - Tesseract 5.4.0 com o `por.traineddata` padrão (14,6 MB, repositório `tessdata`);
  - Python do `.venv` do projeto, via `uv`.
- **PDFs sintéticos de 70 páginas:** gerados com semente fixa. Os números têm DV válido, calculado pelos validadores do próprio projeto.
  - `digital_70.pdf` (675 KiB): texto nativo, com uma tabela posicionada por coordenadas a cada 3 páginas (Nome | CPF | Matrícula | Valor, 12 linhas).
  - `digitalizado_70.pdf` (21,8 MiB): o digital rasterizado em tons de cinza a 200 dpi, gravado como JPEG, com rotação de 0,4°, desfoque leve e nenhum texto.
  - `misto_70.pdf` (11,3 MiB): as páginas pares são nativas, com um logotipo de 160×80 pt (2,6% da página). As ímpares são digitalizadas, com um carimbo de rodapé nativo.
- **Instrumentação:**
  - cronômetros postos por monkeypatch em volta das funções reais, sem editar o projeto;
  - `processar_documento` chamado direto; o custo do spawn foi medido à parte;
  - exportação com todas as entidades em TARJAR mais 1 tarja manual, chamando `_entidades_conhecidas`, `_montar_redacao` e `redigir_pdf` como `exportar` faz;
  - cProfile na exportação do PDF digital.
- **Variância:** a mesma configuração serial mediu 4,8 e 6,8 s/página em execuções diferentes (pouca RAM nesta máquina). Por isso cada comparação A×B foi feita dentro da mesma execução, e os números absolutos são indicativos.
- **Calibração:** você relatou 1,5–2 min para ~70 páginas digitalizadas, ou seja ~1,3–1,7 s/página; aqui foram 6,4 s/página. Seu PC é ~4× mais rápido, e as proporções devem se manter.
- **Caminho real do job:** não usa mais RQ, Redis nem SimpleWorker, que foram removidos na Fase 8.

```
POST /api/documentos → Armazenamento.criar (original.pdf + estado.json)
 → ProcessadorEmProcessos: fila em memória, 2 despachantes, 1 processo spawn por job, timeout 600 s
 → processar_documento (api/jobs.py:186)
    1. extrair → extrair_documento (ocr/hibrido.py:184)
         tem texto nativo? → extract_pdf + OCR de cada imagem ≥ 2% da página (300 dpi)
         senão             → extract_pdf_scanned: OCR da página inteira (300 dpi)
       progresso = 0,5
    2. process_pdf → detect_all por página (normalize → 20 detectores → resolve_entities)
    3. montar_paginas (bboxes no espaço visível, tipos alternativos, ação sugerida)
    4. resultado.json + estado.json (PRONTO, progresso = 1,0)
 Frontend: polling de 1,5 s em GET /api/documentos/{id} (lê só estado.json até ficar pronto)

POST /api/documentos/{id}/exportar (api/app.py:726 — no processo do servidor):
    X1 _entidades_conhecidas → extrair + detectar o original outra vez
    X2 redigir_pdf → extrair o original outra vez → tarjar → limpar → salvar
    X3 verificar_redacao → extrair (com OCR) o resultado → re-detectar
```

### 2.2 Job (do upload até PRONTO)

**Digital**: 3,41 s no total, 0,049 s/página, 0/70 páginas com OCR, 990 entidades.

| Etapa | Total (s) | Por página (s) | % |
|---|---:|---:|---:|
| Extração nativa (texto + caixa por caractere) | 1,787 | 0,026 | 52,4 |
| Localizar regiões de imagem (nenhuma ≥ 2%) | 0,454 | 0,006 | 13,3 |
| Demais custos de `extrair` | 0,188 | 0,003 | 5,5 |
| Detecção — `normalize` | 0,189 | 0,003 | 5,5 |
| Detecção — `cpf_dv` | 0,157 | 0,002 | 4,6 |
| Detecção — `pis_dv` | 0,085 | 0,001 | 2,5 |
| Detecção — outros 17 detectores | 0,208 | 0,003 | 6,1 |
| Detecção — `resolve_entities` | 0,013 | 0,000 | 0,4 |
| Montar páginas (bboxes, alternativas) | 0,223 | 0,003 | 6,5 |
| Gravar `resultado.json` (536 KB) | 0,010 | 0,000 | 0,3 |
| Outros | 0,097 | 0,001 | 2,8 |
| **Total** | **3,411** | **0,049** | **100** |
| *Fora do job: spawn + imports do processo filho* | *1,5–3,0* | — | *+44–88%* |

**Digitalizado**: 447,9 s no total, 6,40 s/página. As 70 páginas passaram por OCR de página inteira (70 chamadas ao tesseract) e saíram 955 entidades.

| Etapa | Total (s) | Por página (s) | % |
|---|---:|---:|---:|
| Renderizar a página a 300 dpi (RGB) | 13,93 | 0,199 | 3,1 |
| Pixmap → imagem PIL | 2,51 | 0,036 | 0,6 |
| Teste de página em branco | 1,34 | 0,019 | 0,3 |
| pytesseract: gravar o PNG temporário | 24,18 | 0,345 | 5,4 |
| **`tesseract.exe`** (por página: média 5,58, mediana 5,22, mín. 3,96, máx. 17,59) | **390,61** | **5,580** | **87,2** |
| pytesseract: ler o TSV e apagar os temporários | 6,93 | 0,099 | 1,5 |
| Montar a página e converter para pontos | 3,15 | 0,045 | 0,7 |
| Extração nativa (para descobrir que não há texto) | 0,22 | 0,003 | 0,05 |
| Demais custos de `extrair` | 3,65 | 0,052 | 0,8 |
| Detecção (tudo) | 0,76 | 0,011 | 0,17 |
| Montar páginas | 0,38 | 0,005 | 0,08 |
| Gravar `resultado.json` (485 KB) | 0,01 | 0,000 | 0,00 |
| Outros | 0,25 | 0,004 | 0,06 |
| **Total** | **447,92** | **6,399** | **100** |

**Misto**: 307,5 s no total, 4,39 s/página, 972 entidades. Houve 70 chamadas de OCR: 35 páginas digitalizadas inteiras e 35 recortes de logotipo.

| Etapa | Total (s) | Por página (s) | % |
|---|---:|---:|---:|
| Extração nativa | 1,31 | 0,019 | 0,4 |
| Localizar regiões de imagem | 0,58 | 0,008 | 0,2 |
| Renderizar o recorte a 300 dpi | 7,30 | 0,104 | 2,4 |
| Pixmap → PIL + teste em branco | 1,99 | 0,028 | 0,6 |
| pytesseract: gravar o PNG temporário | 12,99 | 0,186 | 4,2 |
| **`tesseract.exe`** (scan: ~7,13 s cada; logotipo sem texto: ~0,73 s cada) | **274,95** | **3,928** | **89,4** |
| pytesseract: ler o TSV etc. | 2,24 | 0,032 | 0,7 |
| Montar a página, corrigir vírgulas, juntar, converter para pontos | 2,78 | 0,040 | 0,9 |
| Demais custos de `extrair` | 1,34 | 0,019 | 0,4 |
| Detecção (tudo) | 0,71 | 0,010 | 0,23 |
| Montar páginas | 0,67 | 0,010 | 0,22 |
| Gravar `resultado.json` (511 KB) e outros | 0,61 | 0,009 | 0,2 |
| **Total** | **307,47** | **4,392** | **100** |

Pelas contagens de tipo do job inteiro, o OCR perde entidades em relação ao digital: EMAIL 49 contra 70, RG 60 contra 70 e CPF 355 contra 359. Os demais tipos empatam. O pareamento um a um está na seção 2.4.

### 2.3 Exportação

| Passagem | Digital | Digitalizado | Misto |
|---|---:|---:|---:|
| X1 — `_entidades_conhecidas`: extrai e detecta o original (`app.py:214`) | 3,54 s (28%) | 533,7 s (31%) | 297,9 s (34%) |
| X2 — `redigir_pdf`: extrai o original outra vez (`redacao.py:378`) | 2,65 s (21%) | 570,1 s (33%) | 293,8 s (33%) |
| Tarjar, limpar e salvar | 4,20 s (33%) | 12,4 s (0,7%) | 13,3 s (1,5%) |
| X3 — `verificar_redacao`: OCR do resultado + re-detecção (`verificacao.py:185`) | 2,25 s (18%) | 603,9 s (35%) | 276,2 s (31%) |
| **Total** | **12,6 s** | **1720 s (28,7 min)** | **881 s (14,7 min)** |
| Em relação ao job | 3,7× | 3,8× | 2,9× |
| Chamadas ao tesseract | 0 | 210 | 210 |
| Pico de memória do processo | 172 MB | 546 MB | 240 MB |
| Veredito | **REPROVADA** (288 falsos vazamentos, ver A01) | aprovada | **REPROVADA** (144 falsos vazamentos, ver A01) |

cProfile da exportação digital (17,1 s sob o profiler):

- as 3 extrações nativas somam 8,5 s;
  - `_caixas_do_char` (525 mil chamadas) leva 4,3 s;
  - a tupla de floats por caractere leva 1,6 s;
- `add_redact_annot` (2.426 chamadas): 2,0 s;
- `apply_redactions` (70 chamadas): 2,8 s;
- `normalize` (140 chamadas): 1,7 s.

Cada passagem de OCR da exportação do digitalizado ficou 20–35% mais lenta que a do job. A causa provável é pressão de memória no mesmo processo (pico de 546 MB numa máquina de 3,4 GB); não investiguei a fundo.

### 2.4 Experimentos de OCR

Rodada A usou 20 páginas do digitalizado; rodada B, 12. O gabarito é o texto nativo do `digital_70.pdf`.

| Variante | s/página | Aceleração (vs. serial da mesma rodada) | Saída idêntica¹ | Recall vs. gabarito |
|---|---:|---:|---:|---:|
| A. Serial, como hoje | 4,81 | 1,00× | — | 96,1% (272/283) |
| A. 2 threads, OpenMP padrão | 2,83 | 1,70× | 20/20 | igual |
| A. 3 threads, OpenMP padrão | 2,53 | 1,90× | 20/20 | igual |
| A. 4 threads, OpenMP padrão | 5,10 | **0,94×** | 20/20 | igual |
| B. Serial, OpenMP padrão | 6,75 | 1,00× | — | — |
| B. Serial, `OMP_THREAD_LIMIT=1` | 5,02 | 1,34× | 12/12 | igual |
| B. 2 threads, OMP=1 | 5,64 | 1,20×² | 12/12 | igual |
| B. 3 threads, OMP=1 | 2,65 | 2,55× | 12/12 | igual |
| B. **4 threads, OMP=1** | **2,07** | **3,26×** | **12/12** | igual |
| B. 2 threads, OpenMP padrão | 3,39 | 1,99× | — | — |
| A. Imagem em tons de cinza | 5,29 | 0,91× | 20/20 | igual |
| A. Temporário BMP em vez de PNG (8 páginas) | 7,27 contra 5,70 | 0,78× | 8/8 | igual |
| A. 200 dpi em vez de 300 | 4,86 | 0,99× | diferente | 94,7% (EMAIL 7/20) |

¹ Mesmo `text`, mesmas `char_boxes` e mesmas `low_confidence_words`, página a página.
² Ponto fora da curva, provavelmente paginação de memória: o mesmo par com OpenMP padrão deu 1,7–2,0×.

- **Custo fixo de uma chamada ao tesseract:** 0,518 s, medido numa imagem mínima ("Teste 123"). É o processo mais a carga do modelo.
- **Recall por tipo a 300 dpi (20 páginas):** AGENCIA_CONTA 20/20, CEP 20/20, CNPJ 20/20, CPF 102/104, DATA_NASCIMENTO 18/18, **EMAIL 12/20**, PIS 20/20, PROCESSO_CNJ 20/20, RG 19/20, TELEFONE 21/21.
- **Como o OCR leu os e-mails do corpo (amostra de 12):**
  - 8 vieram com "&" no lugar de "@" (`usuario.ficticio&exemplo.gov.br`), o que o detector ambíguo cobre;
  - 4 vieram com "Q" ou "Q&Q", e 2 desses não geraram entidade nenhuma (ver A09).

### 2.5 Outras medições

- **Spawn + imports por job:** 2,99 / 1,66 / 1,47 s em três medições.
- **JSON:** o `resultado.json` tem 0,48–0,54 MB para 70 páginas. Serializar leva 4–9 ms, desserializar 13–21 ms, e o GET do job pronto 13–18 ms.
- **Regex:** `detect_all` com textos adversariais de 5/10/20 mil caracteres. O pior caso é quadrático, sem explosão exponencial. Uma página típica tem 2–5 mil caracteres.

  | Texto adversarial | 5 mil | 10 mil | 20 mil |
  |---|---:|---:|---:|
  | Dígitos separados por espaço | 0,16 s | 1,07 s | 1,83 s |
  | Linhas de números | 0,21 s | 0,77 s | 2,74 s |
  | "%@" repetido | 0,06 s | 0,22 s | 0,80 s |
  | Demais casos | | | < 0,08 s |

- **Rótulo colado** (`documentos.py:337`), atual contra janela, com resultado idêntico nos três tamanhos:

  | Tamanho do texto | Atual | Com janela |
  |---|---:|---:|
  | 3,8 mil caracteres | 0,024 s | 0,003 s |
  | 15,5 mil caracteres | 0,348 s | 0,008 s |
  | 62,9 mil caracteres | 5,76 s | 0,038 s |

- **`normalize` em 10,7 mil caracteres:** 10,8 ms. Já `unicodedata.is_normalized` no mesmo texto leva 1 µs.
- **Órfãos:** encerrei com `terminate()` um filho por spawn no meio do OCR, como `_encerrar_a_forca` faz. Um `tesseract.exe` continuou vivo, e 15 s depois ainda havia 3 arquivos `tess_*` no `%TEMP%`: o PNG da página, o TSV com o texto e um arquivo vazio.

### 2.6 Hipóteses investigadas e descartadas

| Ideia | O que foi medido | Decisão |
|---|---|---|
| Baixar para 200 dpi | Sem ganho de tempo aqui e com recall menor (EMAIL 7/20 contra 12/20; 94,7% contra 96,1%) | Descartar |
| Imagem em tons de cinza | Saída idêntica no scan cinza, sem ganho mensurável; num scan colorido a identidade não é garantida | Descartar |
| BMP no lugar de PNG | Grava em 0,17 s contra 0,30 s, mas o OCR total fica mais lento | Descartar |
| Pular o OCR das imagens em páginas com texto nativo | Quebra a regra de ouro: um RG digitalizado ou um carimbo colado deixaria de ser lido | Descartar |
| Confiar na camada invisível de OCR de PDF pesquisável | Mesma objeção; o scanner pode ter errado | Descartar (ver também a seção 5) |
| Mais threads sem `OMP_THREAD_LIMIT=1` | 4 threads deram 0,94×, por superinscrição | Só junto com OMP=1 (A05) |
| Otimizar detecção/regex para resolver a lentidão | A detecção é 0,17–0,23% do job com OCR e 20% do job digital (0,7 s) | Não é o gargalo; só os micro-itens A24–A26 |
| Overlap O(n²) | `resolve_entities` leva 0,013 s em 70 páginas (dezenas de entidades por página) | Sem ação |
| Reaberturas do PDF (`_dimensoes`, híbrido) | 0,02–0,14 s por job | Sem ação |
| Concatenação de strings, list × set, cópias | Nada relevante no perfil; `"".join` é usado corretamente | Sem ação |
| Cache de renderização | Cada página é renderizada uma vez por passagem (3% do job) | Sem ação no job; a repetição está na exportação (A06) |
| JSON e polling | 0,5 MB; poucos ms; o polling de 1,5 s lê só `estado.json` | Sem ação |

---

## 3. Achados priorizados

Escalas usadas:

- **Severidade:** alta, média ou baixa.
- **Esforço:** P (horas), M (1–3 dias) ou G (mais que isso).
- **Risco de regressão:** a chance de a correção quebrar algo que funciona hoje.

| ID | Sev. | Categoria | Achado | Esforço | Risco |
|---|---|---|---|---|---|
| A01 | alta | correção / verificação | Verificação reprova CPF seguido de número (tabelas não exportam) | M | médio |
| A02 | alta | correção / privacidade | Tarja manual em página girada aplicada no lugar errado | P | baixo |
| A03 | alta | privacidade / verificação | Nota, marcador e miniatura com dado pessoal sobrevivem | P–M | baixo |
| A04 | alta | privacidade | Imagem e texto do OCR órfãos no `%TEMP%`; tesseract órfão | P–M | baixo |
| A05 | alta | desempenho | OCR serial, com OpenMP disputando núcleos | M | baixo |
| A06 | alta | desempenho / robustez | Exportação refaz o OCR 3×, no servidor, sem timeout | P–G | baixo–médio |
| A07 | média | desempenho percebido | Progresso só 0 → 0,5 → 1,0 | P–M | baixo |
| A08 | média | robustez | TTL fixo desde o upload, nunca renovado | P–M | baixo |
| A09 | média | detecção | E-mail com "@" lido como "Q" não é detectado | P | baixo |
| A10 | média | detecção | Imagem com menos de 2% da página não passa por OCR | P | baixo |
| A11 | média | verificação / privacidade | Texto fora do CropBox/MediaBox sobrevive | M | médio |
| A12 | média | detecção | Falsos negativos de formato (RG, CPF de OCR, DN, CEP antigo…) | M | médio |
| A13 | média | detecção | Falsos positivos (8 dígitos = CEP; chave de NF-e = cartão…) | M | médio |
| A14 | média | detecção / docs | Endereço sem detector, mas TARJAR no perfil | P / G | baixo |
| A15 | média | segurança | Sem HTTPS na rede local | M | baixo |
| A16 | média | robustez | Timeout fixo de 600 s e nenhum timeout por página | P | baixo |
| A17 | média | frontend | Todas as páginas renderizadas de uma vez | M | baixo |
| A18 | média | segurança | pillow e certifi com vulnerabilidades conhecidas | P | baixo–médio |
| A19 | baixa | privacidade | Erro do job expõe caminho do servidor e job_id | P | baixo |
| A20 | baixa | segurança | Login sem limite de tentativas | P | baixo |
| A21 | baixa | operação | `iniciar-rede.ps1` com IP e usuário fixos | P | baixo |
| A22 | baixa | desempenho | Custo fixo de ~0,5 s por chamada ao tesseract | M | médio |
| A23 | baixa | desempenho | Spawn + imports custam 1,5–3,0 s por job | M | baixo |
| A24 | baixa | desempenho | Busca de rótulo colado quadrática | P | baixo |
| A25 | baixa | desempenho | Regex quadrática em entrada patológica | M | médio |
| A26 | baixa | desempenho | Micro-otimizações na extração nativa e na normalização | P | baixo |
| A27 | baixa | robustez | Página gigante vira bomba de memória | P | baixo |
| A28 | baixa | correção | Exportações simultâneas do mesmo job | P | baixo |
| A29 | baixa | usabilidade | PDF com camadas (OCG) nunca exporta | M | baixo |
| A30 | baixa | frontend | Tarjas inacessíveis por teclado e leitor de tela | M | baixo |
| A31 | baixa | manutenção | Documentação divergente do código | P | nenhum |
| A32 | baixa | manutenção | Lacunas de teste | P–M | nenhum |
| A33 | baixa | privacidade (informativo) | PDF com senha de dono sai sem restrições | P | nenhum |
| A34 | baixa | operação | Concorrência e memória com vários usuários | M | baixo |

### A01 — A verificação reprova CPF seguido de número na mesma linha, e tabelas não exportam
- **Severidade:** alta · **Categoria:** correção / verificação pós-redação · **Esforço:** M · **Risco:** médio (afrouxa uma checagem de segurança)
- **Onde:**
  - `src/redator/verificacao.py:259-284` (`_restos_de_cpf`; a regra está nas linhas 264-266);
  - consequência em `src/redator/api/app.py:790-816` (HTTP 500).
- **Evidência:**
  - `digital_70` gerou 288 "vazamentos" em 24 páginas, todos em linhas das tabelas (Nome | CPF | Matrícula | Valor); `misto_70` gerou 144.
  - Reprodução mínima, com o texto que a verificação lê depois da tarja parcial:
    - `Fulano Ficticio .982.247- 12345` é reprovado;
    - `CPF .982.247-  7 dias` é reprovado;
    - CPF seguido de palavra é aprovado.
  - A regra só olha o próximo caractere não branco da linha (`depois = texto[fim:].lstrip(" \t")[:1]`), sem medir distância, então a coluna seguinte da tabela vira "dígito que escapou". A docstring (linhas 245-246) admite errar "para o lado seguro", mas na prática isso acontece em toda tabela.
- **Impacto:** nenhum PDF nativo ou misto com CPF seguido de número na mesma linha exporta (folha de pagamento, relação de servidores, "prazo de 7 dias"…). O usuário recebe 500 e não tem saída pela interface.
- **Correção sugerida:** usar a geometria que a verificação já tem (`char_boxes` da extração do resultado).
  - A redação não reflui o texto: um dígito que escapou fica onde estava, encostado no trecho do meio.
  - Acusar só se o dígito vizinho estiver na mesma linha (sobreposição vertical) e perto do trecho do meio:
    - depois do hífen, a menos de ~2 larguras de dígito (mais uma tolerância);
    - antes do primeiro ponto, a menos de ~3 larguras.
  - Uma coluna de tabela ou um "7 dias" fica além da área dos dígitos removidos.
  - Descartei a alternativa de comparar o dígito vizinho com o dígito esperado daquele CPF: ela ainda dá ~10% de falso alarme por lado.
- **Como provar:**
  1. Os casos de sabotagem de `tests/test_verificacao.py:236-291` continuam reprovando, inclusive `CPF nº .982.247- 5`. Os testes que montam `DocumentExtraction` à mão vão precisar de caixas realistas.
  2. Testes novos:
     - deixar o DV no lugar reprova;
     - deixar o primeiro dígito reprova;
     - coluna numérica de tabela aprova;
     - "7 dias" aprova.
  3. `digital_70` e `misto_70` exportam aprovados.

### A02 — Tarja manual em página girada é aplicada no lugar errado
- **Severidade:** alta · **Categoria:** correção / privacidade · **Esforço:** P · **Risco:** baixo
- **Onde:**
  - `frontend/src/components/PaginaPdf.tsx:127-128`: as coordenadas vêm da tela, no espaço visível (girado);
  - `src/redator/api/jobs.py:93-119`: as caixas das entidades vão para o espaço visível com `rotation_matrix`;
  - `src/redator/api/app.py:355-370`: as caixas manuais são repassadas como chegaram, sem a conversão de volta;
  - `src/redator/redacao.py:408-409`: a tarja é aplicada no espaço sem rotação.
- **Evidência:** caso F de `bench_vazamentos.py`.
  - Página com `/Rotate 90` e tarja manual desenhada sobre uma palavra-alvo, em coordenadas visíveis: a palavra continua no PDF exportado e a verificação aprova.
  - A mesma página sem rotação: a palavra é removida.
- **Impacto:**
  - O revisor vê a tarja no lugar certo na tela, mas no PDF publicado ela fica em outro lugar (ou fora da página) e o conteúdo continua legível.
  - Digitalizações em paisagem costumam vir com /Rotate 90 ou 270.
  - Vale também para os pixels do scan.
- **Correção sugerida:**
  - No `exportar`, converter cada caixa manual com a `derotation_matrix` da página, normalizar e recortar ao retângulo da página.
  - Acrescentar à verificação uma checagem das tarjas manuais, que hoje não são verificadas: depois da redação, `get_text("words", clip=caixa)` vazio.
- **Como provar:**
  - Teste com /Rotate 0, 90, 180 e 270 e uma palavra conhecida sob a tarja manual: ela some nos 4 casos.
  - O caso F passa a dar `texto_alvo_ainda_no_arquivo = false`.

### A03 — Nota, marcador e miniatura com dado pessoal sobrevivem, e a verificação não olha
- **Severidade:** alta · **Categoria:** privacidade / verificação · **Esforço:** P–M · **Risco:** baixo
- **Onde:**
  - `src/redator/redacao.py:417-428`: a limpeza cobre metadados, AcroForm, anexos e JavaScript, mas não anotações, `/Outlines` nem `/Thumb`;
  - `src/redator/verificacao.py:444-463`: só a anotação FileAttachment é verificada;
  - `src/redator/verificacao.py:511-540`: dos sete canais, nenhum é um desses.
- **Evidência:** `bench_vazamentos.py` e `fora_da_caixa.py`, com CPF sintético. Nos três casos a verificação aprova:
  - **nota (anotação Text):** o CPF continua no `/Contents` do PDF exportado. A FreeText, que é desenhada na página, foi detectada e removida;
  - **marcador** com o CPF no título: continua;
  - **miniatura `/Thumb`** com a imagem original da página: continua.
- **Impacto:**
  - Qualquer leitor de PDF mostra os painéis de comentários, marcadores e miniaturas.
  - Documento que circulou para revisão costuma ter notas.
- **Correção sugerida:** na redação, de forma incondicional, porque o revisor nunca viu esses canais:
  - apagar as anotações que não sejam Link ou Redact;
  - apagar o `/Thumb` de cada página;
  - remover os marcadores. Decisão sua: removê-los todos, ou rodar a detecção nos títulos e remover só os que acusarem, já que marcadores ajudam a navegar em PDF longo.
  - na verificação, criar um canal novo que reprova se algum desses objetos sobrar.
- **Como provar:**
  - Os 3 casos passam a dar `cpf_ainda_no_arquivo_redigido = false`.
  - PDFs sem esses objetos saem com a mesma lista de objetos de hoje.
  - Suíte inteira verde.

### A04 — Imagem da página e texto do OCR ficam órfãos no `%TEMP%`, e o tesseract continua vivo
- **Severidade:** alta · **Categoria:** privacidade (LGPD, retenção) · **Esforço:** P para (a), M para (b) · **Risco:** baixo
- **Onde:**
  - `.venv/Lib/site-packages/pytesseract/pytesseract.py:207-219`: grava `tess_*_input.PNG` e o TSV em `tempfile.gettempdir()` e só apaga no `finally`;
  - `src/redator/api/executor.py:193-209`: `_encerrar_a_forca` encerra só o filho, não o neto;
  - `src/redator/api/storage.py:11-15`: afirma que texto extraído nunca vai para o disco.
- **Evidência:** `orfao.py`, com o filho encerrado no meio do OCR.
  - Um `tesseract.exe` continuou vivo.
  - Os 3 arquivos (PNG da página inteira, TSV com o texto reconhecido e um arquivo vazio) continuavam no `%TEMP%` 15 s depois.
  - Ficam fora do diretório do job, onde TTL, DELETE, purga e limpeza de subida/desligamento não chegam.
  - Mesmo sem falha, cada página passa ~5 s no `%TEMP%` como PNG + TSV.
- **Impacto:** dado pessoal retido sem prazo quando acontece:
  - timeout de 600 s;
  - desligamento com job em andamento;
  - queda ou falta de energia;
  - queda do servidor durante uma exportação, que roda no processo do servidor.
- **Correção sugerida:**
  - (a) No filho, fazer `tempfile.tempdir = <diretório do job>/tmp` antes do OCR, para os temporários morrerem com o job. No servidor (exportação), usar `<diretório base>/tmp` e limpá-lo na subida.
  - (b) No timeout, matar a árvore de processos: Job Object do Windows com KILL_ON_JOB_CLOSE, ou `taskkill /T /F /PID`. Também dá para passar `timeout=` ao `image_to_data`, que mata o tesseract.
  - (c) Corrigir a frase de `storage.py`.
- **Como provar:**
  - `orfao.py` passa a mostrar 0 `tess_*` fora do job e 0 `tesseract.exe` depois do encerramento.
  - A saída do OCR fica idêntica, já que a pasta temporária não altera a imagem.

### A05 — OCR serial, um tesseract por vez, com OpenMP disputando núcleos
- **Severidade:** alta (é a queixa principal) · **Categoria:** desempenho · **Esforço:** M · **Risco:** baixo
- **Onde:**
  - `src/redator/ocr/scanned.py:103-115` e `src/redator/ocr/hibrido.py:170-178`: laços seriais;
  - `src/redator/ocr/tesseract_engine.py:245`: já põe `TESSDATA_PREFIX` no ambiente, e é o lugar natural para `OMP_THREAD_LIMIT`.
- **Evidência:** seção 2.4.
  - `OMP_THREAD_LIMIT=1` sozinho: 1,34×;
  - com 3 threads: 2,55×; com 4 threads: 3,26×;
  - saída idêntica em todas as páginas;
  - sem OMP=1, 4 threads pioram (0,94×), porque são 4 tesseracts mais as threads OpenMP de cada um em 4 núcleos.
- **Impacto:** o tesseract é 87–89% do job e de cada passagem da exportação. No seu PC, se tiver 4 núcleos, 70 páginas digitalizadas devem cair de 1,5–2 min para ~30–50 s; com 2 núcleos, o ganho fica em ~1,3–1,7×.
- **Correção sugerida:**
  1. `os.environ.setdefault("OMP_THREAD_LIMIT", "1")` em `TesseractEngine.__init__`.
  2. Um helper único de OCR em paralelo, usado pelo caminho digitalizado e pelo híbrido:
     - renderizar em série na thread principal, porque o PyMuPDF não é thread-safe;
     - mandar `motor.extract_text(imagem)` para um `ThreadPoolExecutor` com N workers;
     - juntar os resultados na ordem das páginas e fazer `para_pontos` na thread principal;
     - manter no máximo N+1 imagens em memória (~26 MB cada, A4 a 300 dpi em RGB).
  3. N configurável (por exemplo `REDATOR_OCR_PARALELO`), com padrão `max(1, núcleos // maximo_jobs)`, para dois jobs simultâneos não passarem dos núcleos. Para um usuário só, use `maximo_jobs=1` e N = núcleos.
- **Como provar:**
  - Script de equivalência entre o código antigo e o novo, nos 3 PDFs sintéticos e em PDFs reais seus, lidos localmente e sem copiá-los para fora:
    - por página: `text`, `char_boxes` e `low_confidence_words` iguais;
    - no fim: lista de entidades igual (tipo, start, end, texto, bboxes).
  - Medir a memória com N de 2 a 4 na máquina de produção.

### A06 — A exportação refaz a extração/OCR completa 3 vezes, no processo do servidor, sem timeout
- **Severidade:** alta · **Categoria:** desempenho / robustez · **Esforço:** P para (a), M para (b) e (d), G para (c) · **Risco:** baixo para (a), médio para (b) e (c)
- **Onde:**
  - X1 em `src/redator/api/app.py:214`;
  - X2 em `src/redator/redacao.py:378`;
  - X3 em `src/redator/verificacao.py:185`;
  - `src/redator/api/app.py:726`: `def exportar` síncrono, no threadpool do servidor, sem limite de concorrência nem timeout.
- **Evidência:** seção 2.3. O digitalizado levou 1720 s (3,8× o job), com 210 chamadas ao tesseract e pico de 546 MB no processo do servidor.
- **Impacto:**
  - No seu PC, uma estimativa de ~5–6 min para exportar 70 páginas digitalizadas, sem nenhum progresso na tela.
  - Pode passar do TTL (A08).
  - Um PDF que trave o PyMuPDF prende uma thread do servidor para sempre.
- **Correção sugerida**, em ordem:
  - **(a) Compartilhar a extração entre X1 e X2 (−1/3 do tempo):** criar `redigir_pdf(..., extraido=documento)` opcional, e `exportar` passa a extração que X1 já fez. As duas passagens leem o mesmo arquivo com a mesma função, então o resultado é idêntico por construção.
  - **(b) Gravar a extração do job (−2/3, decisão sua):** salvar texto, caixas e palavras de baixa confiança em `extracao.json.gz` no diretório do job, e X1/X2 passam a ler de lá.
    - O dado já está no mesmo diretório (o próprio PDF) e tem o mesmo TTL, mas isso contraria `storage.py:11-15`.
    - Bônus: acaba a dependência de o OCR ser determinístico (`_entidades_conhecidas` levanta RuntimeError se divergir).
  - **(c) Acelerar X3:** ele não pode sair, porque é o leitor independente, mas fica 2,5–3,3× mais rápido com A05. Numa fase futura, dá para reaproveitar o OCR das páginas cujo pixmap no resultado tem o mesmo hash do original (as páginas sem tarja).
  - **(d) Isolar a exportação:** rodá-la no executor, em processo filho com timeout, e limitar exportações simultâneas.
- **Como provar:**
  - (a) Por página, as mesmas caixas passadas a `add_redact_annot`; o mesmo `RelatorioRedacao`; o mesmo veredito da verificação nos 3 PDFs.
  - (b) A extração gravada e relida é igual à original, página a página.
  - (c) O hash é calculado sobre exatamente a imagem enviada ao tesseract.

### A07 — O progresso não reflete a etapa real (0 → 0,5 → 1,0)
- **Severidade:** média · **Categoria:** desempenho percebido / infraestrutura · **Esforço:** P–M · **Risco:** baixo
- **Onde:** `src/redator/api/jobs.py:63` (`_PROGRESSO_EXTRAIDO = 0.5`) e `frontend/src/components/Upload.tsx:22`.
- **Evidência:** no digitalizado, 99,7% do tempo passa antes do primeiro avanço; depois o progresso vai de 0,5 a 1,0 em ~1 s.
- **Impacto:** a barra fica parada em 0% durante todo o OCR e parece travada.
- **Correção sugerida:**
  - Callback por página nas funções de extração.
  - `processar_documento` grava progresso = 0,05 + 0,9 × páginas/total, no máximo 1 vez por segundo (a gravação atômica já existe).
  - Opcional: um campo `etapa` ("Lendo página 12 de 70"). Isso exige mudar o frontend e refazer o `dist` numa máquina com Node.
- **Como provar:** as entidades ficam idênticas, porque só o `estado.json` muda; e um teste garante que o progresso é monotônico.

### A08 — TTL de 30 min contado do upload e nunca renovado
- **Severidade:** média · **Categoria:** robustez · **Esforço:** P–M · **Risco:** baixo
- **Onde:**
  - `src/redator/api/storage.py:189` (`expira_em` = criação + TTL);
  - `storage.py:261` (o `obter` apaga job vencido);
  - `src/redator/api/app.py:411-413` (varredor a cada 300 s).
- **Evidência:** aqui o job levou 7,5 min e a exportação 28,7 min, mais que os 30 min. No seu PC sobram ~20–25 min para revisar 70 páginas.
- **Impacto:**
  - O revisor que demora perde todas as decisões.
  - Uma exportação longa pode ter o job apagado no meio. No Windows, o arquivo aberto faz a remoção falhar, com log CRITICAL e nova tentativa.
- **Correção sugerida:**
  - Renovar `expira_em` a cada acesso, até um teto absoluto (por exemplo, 2 h desde o upload).
  - Não purgar job com exportação em andamento.
  - Mostrar na tela quando o job expira.
- **Como provar:** testes de renovação e do teto; nada muda em detecção nem redação.

### A09 — E-mail lido pelo OCR com "@" → "Q" não é detectado nem sinalizado
- **Severidade:** média · **Categoria:** detecção · **Esforço:** P · **Risco:** baixo
- **Onde:** `src/redator/detectors/contato.py:77-80`, que só aceita "&".
- **Evidência:**
  - Recall de EMAIL no digitalizado: 12/20.
  - Na amostra (seção 2.4), 2 e-mails não geraram nenhuma entidade.
  - No job inteiro: 49 EMAIL no digitalizado, contra 70 no digital.
- **Impacto:** e-mail publicado em documento digitalizado, sem nenhuma sinalização.
- **Correção sugerida:**
  - No padrão só-OCR, aceitar também "Q", "Q&", "&Q", "(@" e "©" entre a parte local e um domínio com TLD, com a mesma confiança baixa de hoje.
  - Isso depende da fonte: medir em digitalizações reais.
- **Como provar:** a mudança só acrescenta casamentos, então o recall não cai. Contar as detecções novas em texto de OCR sem e-mail para medir o falso positivo.

### A10 — Imagens com menos de 2% da página não passam por OCR
- **Severidade:** média · **Categoria:** detecção · **Esforço:** P · **Risco:** baixo (o custo é só de desempenho)
- **Onde:** `src/redator/ocr/hibrido.py:32` e `:70-72`.
- **Evidência:** um CPF numa imagem de 240×24 pt (1,15% da página) gerou 0 detecções, e a verificação aprovou.
- **Impacto:** carimbo, recorte digitalizado ou bloco de assinatura com CPF passam.
- **Correção sugerida:**
  - Baixar o limite (por exemplo, 0,2%) e exigir uma altura mínima absoluta (por exemplo, 6 pt).
  - Medir quantas regiões a mais aparecem em documentos reais: cada uma custa pelo menos 0,5 s (A22).
- **Como provar:** a mudança só aumenta a cobertura; medir o tempo extra.

### A11 — Texto fora do CropBox (escondido por recorte) ou do MediaBox sobrevive
- **Severidade:** média · **Categoria:** verificação / privacidade · **Esforço:** M · **Risco:** médio
- **Onde:**
  - `src/redator/pdf/extract.py:258`: `get_text("rawdict")` respeita o recorte;
  - `src/redator/redacao.py:404-415`;
  - `src/redator/verificacao.py:153-210`.
- **Evidência:** `fora_da_caixa.py`.
  - CPF fora do CropBox: não é detectado. No PDF exportado ele continua no stream de conteúdo e volta no `get_text` assim que o recorte é removido. A verificação aprova.
  - CPF fora do MediaBox: continua no stream decodificado.
- **Impacto:** "recortar para esconder" é um padrão clássico de vazamento, e qualquer ferramenta que redefina o recorte revela o texto.
- **Correção sugerida:**
  - Na redação, apagar todo conteúdo fora do CropBox, com tarjas cobrindo a área do MediaBox que fica fora do CropBox, para publicar só o que se vê.
  - Na verificação, extrair com CropBox = MediaBox e sem `TEXT_MEDIABOX_CLIP`, e reprovar se sobrar texto fora da área visível.
  - Não confirmei se `apply_redactions` alcança conteúdo fora do MediaBox.
- **Como provar:** PDFs sem conteúdo fora da área visível saem iguais aos de hoje (comparar texto extraído e páginas renderizadas).

### A12 — Falsos negativos de formato
- **Severidade:** média · **Categoria:** detecção · **Esforço:** M · **Risco:** médio (mais falso positivo)
- **Evidência:** `sonda_deteccao.py`, só com valores sintéticos. Não foram detectados:
  - RG `MG-12.345.678`, `1.234.567 SSP/SP` e `nº 12.345.678 SSP/SP`: o padrão em `src/redator/detectors/contextual.py:49-51` exige DV ou só dígitos;
  - CPF com rótulo e espaço junto ao hífen ou ao ponto (`… 247 - 25`, `529. 982…`), comum em OCR;
  - CPF com rótulo e a letra O no lugar de 0;
  - data de nascimento por extenso, com ano de 2 dígitos ou com rótulo `DN:`;
  - CEP no formato antigo `18.045-310`;
  - `CID10 F32.1`;
  - telefone `(015) 9xxxx-xxxx` e fixo sem DDD.

  Estes não são falha, porque são decisões documentadas:
  - CPF sem rótulo com DV inválido;
  - nome, que o perfil publica;
  - PIS sem rótulo, que exige rótulo por decisão do DPO (`documentos.py:178-180`).
- **Impacto:** dado pessoal não sinalizado, que depende só da atenção do revisor.
- **Correção sugerida:**
  - Caso a caso, cada um com teste no golden set e medição de falso positivo.
  - No OCR, tolerar " - " e ". " dentro do CPF quando há rótulo e o DV fecha.
- **Como provar:** o recall por tipo no golden set (`tests/fixtures`) não cai em nenhum tipo; os falsos positivos novos são listados.

### A13 — Falsos positivos que viram trabalho de revisão
- **Severidade:** média · **Categoria:** detecção · **Esforço:** M · **Risco:** médio
- **Onde:**
  - CEP em `src/redator/detectors/contato.py:68`: o hífen é opcional, então todo número de 8 dígitos vira CEP;
  - telefone em `contato.py:60-66`;
  - agência/conta em `contextual.py:54`;
  - detectores de cartão (Luhn), CNJ, CNS e título dentro de sequências numéricas longas.
- **Evidência:** casos isolados:

  | Texto | Detectado como |
  |---|---|
  | `Matricula 12345678` | CEP |
  | `referente a 20260045 e 20260046` | 2 × CEP |
  | `Nota fiscal 11987654321` | TELEFONE |
  | `Na conta 2025` | AGENCIA_CONTA |

  Em 2000 amostras aleatórias de cada formato:

  | Formato | CARTAO_CREDITO | Outros |
  |---|---|---|
  | Chave de NF-e (44 dígitos em grupos de 4) | 380 (19%) | PROCESSO_CNJ 41, TITULO_ELEITOR 22 |
  | Linha digitável de boleto | 181 (9%) | CNS 45, CPF 40, CNPJ 25, TITULO 5 |

- **Impacto:** a exportação exige uma decisão para cada entidade. Cada falso positivo é mais um clique, e o excesso empurra o revisor para "Tarjar todos" ou "Não tarjar todos" sem olhar.
- **Correção sugerida:**
  - Um pré-passo que reconhece chave de NF-e e linha digitável (formatos fixos) e descarta os candidatos dentro delas.
  - CEP sem hífen só com o rótulo "CEP" ou com cidade/UF perto.
- **Como provar:** nenhum verdadeiro positivo do golden set se perde; contar os falsos positivos eliminados na sonda.

### A14 — Endereço não tem detector, mas está como TARJAR no perfil
- **Severidade:** média · **Categoria:** detecção / documentação · **Esforço:** P para documentar, G para o detector · **Risco:** baixo
- **Onde:**
  - `src/redator/perfil.py:75` (ENDERECO → TARJAR);
  - `src/redator/entities.py:58,117` (método NER, que não está implementado);
  - o README não diz que endereço fica de fora.
- **Evidência:** `residente na Rua das Acacias, nº 184, apto 32` não gerou nenhuma entidade. Só o CEP, quando houver, é tarjado.
- **Impacto:** quem usa espera algo que não acontece, e o endereço residencial é publicado se o revisor não fizer tarja manual.
- **Correção sugerida:**
  - Agora: avisar no README e na tela de revisão.
  - Depois: um detector contextual de logradouro (Rua/Av./Travessa… + número) com confiança baixa, medido no golden set.

### A15 — Sem HTTPS na rede local
- **Severidade:** média · **Categoria:** segurança · **Esforço:** M · **Risco:** baixo
- **Onde:**
  - `src/redator/api/servidor.py:86` (uvicorn sem TLS);
  - `iniciar-rede.ps1:2`;
  - já está entre as pendências em `DECISOES.md:1046-1064`.
- **Impacto:** a senha (Basic, só em base64) e os PDFs com dados pessoais trafegam em claro, e qualquer máquina da rede ou do Wi-Fi pode capturá-los.
- **Correção sugerida:** certificado interno com `ssl_certfile` e `ssl_keyfile` no uvicorn, ou proxy reverso (IIS ou Caddy) na mesma máquina.

### A16 — Timeout fixo de 600 s e nenhum timeout por página
- **Severidade:** média · **Categoria:** robustez · **Esforço:** P · **Risco:** baixo
- **Onde:**
  - `src/redator/api/config.py:54`;
  - `src/redator/ocr/tesseract_engine.py:262-267` (sem `timeout=`).
- **Evidência:**
  - 70 páginas digitalizadas levaram 448 s, então ~94 páginas estouram nesta máquina e ~400 no seu PC.
  - Com A05, esse limite sobe 2,5–3×.
  - A página mais lenta levou 17,6 s.
- **Impacto:** documento grande falha no fim, depois de minutos de espera, e o timeout deixa órfãos (A04).
- **Correção sugerida:**
  - Timeout proporcional às páginas (por exemplo, 60 s + 20 s por página, com teto).
  - `timeout=` em cada chamada ao tesseract (por exemplo, 120 s).
  - Mensagem orientando a dividir o PDF.

### A17 — O frontend renderiza todas as páginas de uma vez
- **Severidade:** média · **Categoria:** frontend · **Esforço:** M · **Risco:** baixo (só interface)
- **Onde:**
  - `frontend/src/components/RevisaoDocumento.tsx:244-266`: todas as páginas, com `estado.tarjas.filter(...)` e callbacks novos a cada render;
  - `frontend/src/components/PaginaPdf.tsx:71-113`: canvas na resolução do DPR, refeito a cada zoom;
  - não há `React.memo`.
- **Evidência:** é cálculo, não medição no navegador.
  - Uma página A4 em escala 1,5 tem ~893×1263 px; a 4 B por pixel são ~4,5 MB por canvas.
  - 70 páginas somam ~315 MB com DPR 1 e ~1,3 GB com DPR 2.
  - As 70 renderizações disparam juntas ao abrir o documento.
- **Impacto:**
  - Abertura lenta e aba pesada em máquina modesta ou tela HiDPI.
  - Cada decisão re-renderiza as sobreposições de todas as páginas.
- **Correção sugerida:**
  - Renderizar só as páginas perto da área visível (IntersectionObserver) e liberar os canvas distantes.
  - `React.memo` com callbacks estáveis.
  - Exige refazer o `dist` numa máquina com Node.
- **Como provar:** detecção e exportação não mudam; para a mesma sequência de cliques, o corpo da exportação tem de ser o mesmo.

### A18 — Dependências com vulnerabilidades conhecidas
- **Severidade:** média · **Categoria:** segurança · **Esforço:** P · **Risco:** baixo–médio (o pillow muda de versão maior)
- **Evidência:** `uv audit --frozen`, embutido no uv 0.12.17 e ainda experimental. Ele consultou a base OSV; só nomes e versões de pacotes saíram da máquina.
  - **pillow 12.3.0:** 62 avisos, todos corrigidos na 13.0.0. Incluem estouro de heap em decodificadores JPEG/TIFF/FPX, bypass da proteção contra bomba de descompressão e DoS no `PdfParser`.
  - **certifi 2026.7.22:** 2 avisos (CAs comprometidas), corrigidos na 2026.10.18.
  - Os outros 32 pacotes, PyMuPDF incluso, não têm aviso.
  - O npm audit não rodou (seção 5).
- **Exposição real:** baixa.
  - O redator só usa o Pillow para embrulhar o pixmap do PyMuPDF (`Image.frombytes`) e gravar o PNG do pytesseract; nenhum arquivo enviado pelo usuário é decodificado pelo Pillow.
  - O certifi não é usado em execução, porque o redator não faz HTTPS de saída.
- **Correção sugerida:** subir para pillow ≥ 13.0.0 e certifi ≥ 2026.10.18. É mudança de dependência e precisa do seu ok.
- **Como provar:** suíte inteira, mais o teste de equivalência do OCR (A05), já que o PNG enviado ao tesseract vem do Pillow.

### A19 — O erro do job expõe o caminho do servidor e o job_id
- **Severidade:** baixa · **Categoria:** privacidade · **Esforço:** P · **Risco:** baixo
- **Onde:** `src/redator/api/jobs.py:228`.
- **Evidência:**
  - PDF truncado e PDF sem páginas geram `FileDataError` com o caminho completo `C:\Users\<usuário>\…\<job_id>\original.pdf` no campo `erro`, que a interface mostra.
  - PDF com senha de abertura gera `ValueError` sem caminho.
- **Impacto:**
  - Revela o usuário do Windows e a estrutura de pastas a qualquer usuário autenticado.
  - O filtro que mascara o job_id no log não vale para a resposta.
- **Correção sugerida:** traduzir as exceções conhecidas em mensagens fixas ("PDF corrompido", "PDF protegido por senha", "PDF sem páginas") e registrar só o tipo no log.

### A20 — Login sem limite de tentativas
- **Severidade:** baixa · **Categoria:** segurança · **Esforço:** P · **Risco:** baixo
- **Onde:** `src/redator/api/acesso.py`, que usa Basic com `compare_digest` mas não conta falhas. Está entre as pendências em `DECISOES.md:1046-1064`.
- **Correção sugerida:** bloqueio temporário por IP depois de N falhas, em memória e com log.

### A21 — `iniciar-rede.ps1` com IP e usuário fixos
- **Severidade:** baixa · **Categoria:** operação · **Esforço:** P · **Risco:** baixo
- **Onde:** `iniciar-rede.ps1:2-3` (IP `192.168.15.245` e usuário `teste`). A senha é pedida sem eco, o que está ok.
- **Impacto:**
  - Se o DHCP trocar o IP, o servidor não sobe.
  - "teste" é um nome de usuário fácil de adivinhar.
- **Correção sugerida:** receber o IP por parâmetro ou detectá-lo, e tirar o usuário do ambiente.

### A22 — Custo fixo de ~0,5 s por chamada ao tesseract
- **Severidade:** baixa (a correção exige dependência nova) · **Categoria:** desempenho · **Esforço:** M · **Risco:** médio
- **Onde:** `src/redator/ocr/tesseract_engine.py:262`. O pytesseract abre um processo e carrega o modelo a cada chamada.
- **Evidência:**
  - 0,518 s numa imagem mínima.
  - No misto, os 35 logotipos sem texto custaram 25 s.
- **Correção sugerida:** usar `tesserocr`, uma API em processo que carrega o modelo uma vez.
  - É dependência nova: precisa do seu ok e de wheel para Windows.
  - Traz a própria versão do Tesseract, então a saída pode mudar.
- **Como provar:** comparar com o pytesseract página a página. Se não ficar idêntico, medir o recall por tipo contra o gabarito e decidir.

### A23 — Cada job paga 1,5–3,0 s de spawn e imports
- **Severidade:** baixa · **Categoria:** desempenho · **Esforço:** M · **Risco:** baixo
- **Onde:** `src/redator/api/executor.py:71`.
- **Evidência:** `spawn_custo.py` mediu 2,99, 1,66 e 1,47 s. Num PDF digital de 70 páginas (job de 3,4 s), isso soma 44–88%.
- **Correção sugerida:** manter um filho de reserva já com os imports feitos, esperando o próximo job. Continua sendo um processo por job, só que já aquecido.
- **Como provar:** entidades idênticas, já que o código do job não muda.

### A24 — Busca de rótulo colado é quadrática
- **Severidade:** baixa · **Categoria:** desempenho · **Esforço:** P · **Risco:** baixo
- **Onde:** `src/redator/detectors/documentos.py:337`. Para cada candidato, `colado.rotulo.search(texto, 0, match.start())` varre o texto desde o início.
- **Evidência:** em 62,9 mil caracteres, de 5,76 s para 0,038 s com janela; resultado idêntico nos 3 tamanhos testados.
- **Correção sugerida:**
  - Usar `search(texto, max(0, match.start() - JANELA), match.start())`, com JANELA ≥ maior rótulo + separador.
  - Os padrões em `src/redator/detectors/_rotulo.py:48-51` têm poucos caracteres, e em Python o lookbehind enxerga antes de `pos`.
- **Como provar:** teste de propriedade com textos aleatórios (antigo e novo idênticos), mais o golden set.

### A25 — Regex com crescimento quadrático em entrada patológica
- **Severidade:** baixa · **Categoria:** desempenho · **Esforço:** M · **Risco:** médio
- **Evidência:** seção 2.5. Em 20 mil caracteres chega a 1,8–2,7 s, com `cpf_dv`, `pis_dv` e o e-mail dominando. Não há explosão exponencial.
- **Impacto:** uma planilha densa impressa em fonte pequena pode levar 1–3 s por página só na detecção.
- **Correção sugerida:** só agir se aparecer em documento real, limitando o alcance do padrão tolerante (`src/redator/detectors/_fronteiras.py`).

### A26 — Micro-otimizações na extração nativa e na normalização
- **Severidade:** baixa · **Categoria:** desempenho · **Esforço:** P · **Risco:** baixo
- **Onde:**
  - `src/redator/pdf/extract.py:217`: `tuple(float(v) for v in bbox)` por caractere, 2,6 milhões de chamadas no perfil;
  - `src/redator/normalize.py:65-106`: normaliza mesmo quando o texto já está em NFKC.
- **Evidência:**
  - `_caixas_do_char` somou 4,3 s em 3 extrações de 70 páginas.
  - `normalize` levou 1,7 s em 140 páginas, enquanto `is_normalized` custa 1 µs.
- **Correção sugerida:**
  - Trocar por `tuple(bruto["bbox"])`, já que o rawdict entrega float.
  - Atalho com `unicodedata.is_normalized("NFKC", texto)` → mapa identidade, mas só se `normalize` não fizer outras trocas além do NFKC (conferir).
  - Ganho de ~0,5–1 s por 70 páginas digitais.
- **Como provar:** `CharBox`, texto e mapa de offsets idênticos no golden set e nos 3 PDFs.

### A27 — Página gigante vira bomba de memória ao renderizar a 300 dpi
- **Severidade:** baixa · **Categoria:** robustez · **Esforço:** P · **Risco:** baixo
- **Onde:** `src/redator/ocr/scanned.py:105` e `src/redator/ocr/hibrido.py:104`.
- **Evidência:** é só cálculo; não executei para não derrubar a máquina. Uma página de 200×200 pol (o máximo do formato) a 300 dpi dá 60.000×60.000×3 B ≈ 10,8 GB.
  - No job, só o processo filho morre.
  - Na exportação, a renderização roda no processo do servidor.
- **Correção sugerida:** limitar os pixels por página (baixar o dpi acima de ~50 MP) ou recusar páginas maiores que A0.

### A28 — Exportações simultâneas do mesmo job
- **Severidade:** baixa · **Categoria:** correção · **Esforço:** P · **Risco:** baixo
- **Onde:**
  - `src/redator/api/app.py:726-828`: não há trava por job;
  - o botão só fica desabilitado na mesma aba (`RevisaoDocumento.tsx`, `disabled={exportando}`).
- **Impacto:**
  - Com duas abas, duas redações gravam o mesmo `redigido.pdf`.
  - A primeira a terminar destrói o job, e a segunda falha.
- **Correção sugerida:** um estado "exportando" por job, com 409 para a segunda chamada.

### A29 — PDF com camadas (OCG) nunca exporta
- **Severidade:** baixa · **Categoria:** usabilidade / verificação · **Esforço:** M · **Risco:** baixo
- **Onde:**
  - `src/redator/verificacao.py:487-508`: qualquer OCG reprova;
  - `src/redator/redacao.py:306-320`: a redação só avisa.
- **Impacto:** PDFs de CAD ou diagramação com camadas sempre dão 500, sem saída pela interface.
- **Correção sugerida (decisão sua):**
  - remover o conteúdo das camadas desligadas antes da redação;
  - ou, ao menos, dar uma mensagem clara na interface.

### A30 — Tarjas inacessíveis por teclado e leitor de tela
- **Severidade:** baixa · **Categoria:** frontend / acessibilidade · **Esforço:** M · **Risco:** baixo
- **Onde:** `frontend/src/components/EntidadeOverlay.tsx:167-177`: são `div` com `onClick`, sem `role`, `tabIndex` nem tratamento de tecla.
- **Impacto:**
  - A decisão por entidade só é possível com mouse.
  - O leitor de tela não anuncia as caixas.
  - O painel oferece ações em grupo por tipo.
- **Correção sugerida:**
  - Pôr `role="button"`, `tabIndex`, Enter/Espaço e um `aria-label` com tipo e estado.
  - Permitir navegar entre as entidades com Tab.

### A31 — Documentação divergente do código
- **Severidade:** baixa · **Categoria:** manutenção · **Esforço:** P · **Risco:** nenhum
- **Divergências encontradas:**
  - `src/redator/api/storage.py:4-7` e `:255` ainda falam do worker e do scheduler do RQ, removidos na Fase 8.
  - `storage.py:11-15` diz que texto extraído nunca vai para o disco, o que é falso durante o OCR (A04).
  - O item 5 da Fase 5 em `DECISOES.md:759-773` diz que `redigir_pdf` usa `extract_pdf`; hoje ele usa `extrair_documento`, com OCR.
  - Fala-se em "19 tipos", mas o código tem 18 `EntityType`, dos quais 16 têm detector (NOME e ENDERECO não têm). O README lista 16, o que está certo.
  - A descrição desta tarefa citava RQ, Redis e SimpleWorker, que não fazem mais parte do caminho.

### A32 — Lacunas de teste
- **Severidade:** baixa · **Categoria:** manutenção · **Esforço:** P–M · **Risco:** nenhum
- **Linha de base:**
  - 1444 testes passaram e 4 foram pulados, em 82,7 s;
  - cobertura de linhas de 95% (2.473 comandos, 120 não cobertos);
  - módulos com menor cobertura: `api/app.py` 90%, `api/executor.py` 86%, `api/config.py` 85%, `api/instancia.py` 85%.
- **O que falta testar** (todos os casos foram reproduzidos acima):
  - tabela nativa com CPF seguido de número passando pela verificação (A01);
  - tarja manual em página girada (A02);
  - nota, marcador e miniatura (A03);
  - CropBox (A11);
  - órfãos depois de timeout (A04);
  - teste de equivalência para as otimizações (A05, A06);
  - um teste de tempo marcado como "lento", com limite folgado.
- **Organização do código:**
  - O tamanho dos módulos está ok. O maior, `api/app.py` (749 linhas), mistura rotas com a montagem da exportação; mover `_entidades_conhecidas` e `_montar_redacao` para um `exportacao.py` facilitaria a fase 2.
  - Os laços de OCR de `scanned.py` e `hibrido.py` repetem a mesma sequência (renderizar → motor → pontos). O paralelismo de A05 deve nascer num helper único.

### A33 — PDF com senha de dono sai sem as restrições (informativo)
- **Severidade:** baixa · **Categoria:** privacidade · **Esforço:** P (documentar) · **Risco:** nenhum
- **Evidência:** caso H. Uma entrada criptografada, com permissões restritas, saiu sem criptografia, e a verificação aprovou.
- **Comentário:** é aceitável, porque o resultado é público por definição; vale só documentar.

### A34 — Concorrência e memória com vários usuários
- **Severidade:** baixa · **Categoria:** operação · **Esforço:** M · **Risco:** baixo
- **Evidência:** é só cálculo; não fiz teste de carga.
  - Até 2 jobs (cada um com ~200 MB, mais o tesseract) e exportações sem limite no processo do servidor (pico de 546 MB por exportação de digitalizado).
  - Numa máquina de 3,4 GB, 2 exportações e 2 jobs ao mesmo tempo chegam a ~1,5–2 GB, o que já causa paginação.
  - Com A05, cada job ainda abre N tesseracts.
- **Correção sugerida:**
  - Semáforo de exportação (1–2 simultâneas) e A06(d).
  - Dimensionar `maximo_jobs` × N pelos núcleos e pela RAM da máquina servidora.

---

## 4. Plano de implementação

Os ganhos de desempenho vêm primeiro, ordenados por retorno sobre risco. Cada fase só termina com o critério de teste atendido.

**Regra de ouro:** nenhuma otimização reduz cobertura nem enfraquece redação ou verificação. As que mudariam o resultado (200 dpi, pular imagens, confiar na camada do scanner) ficaram de fora (seção 2.6).

### Trilha paralela — corrigir já (esforço P, independente de desempenho)
- **Itens:**
  - **A01:** tabelas não exportam;
  - **A02:** rotação da tarja manual;
  - **A03:** nota, marcador e miniatura;
  - **A04:** órfãos no `%TEMP%`;
  - **A19:** mensagem de erro.
- **Critério:**
  - os testes novos listados em cada achado, mais a suíte inteira verde;
  - `bench_vazamentos.py` sem nenhum caso com dado ainda no arquivo, exceto CropBox/MediaBox, que ficam para a fase 4;
  - `orfao.py` sem arquivos órfãos;
  - `digital_70` e `misto_70` exportam aprovados.

### Fase 1 — Job mais rápido, com resultado idêntico (A05, A07, A16)
- **Passos:**
  1. `OMP_THREAD_LIMIT=1`. É uma linha, dá 1,34× e a saída fica idêntica.
  2. OCR em paralelo, com um helper único para o caminho digitalizado e o híbrido; N configurável.
  3. Progresso por página.
  4. Timeout proporcional às páginas e timeout por chamada ao tesseract.
- **Ganho esperado:** OCR 2,5–3,3× mais rápido com 4 núcleos, o que vale para o job e para cada passagem da exportação.
- **Critério:**
  - o script de equivalência (antigo × novo) dá extração página a página (`text`, `char_boxes`, `low_confidence_words`) e entidades finais idênticas nos 3 PDFs sintéticos e em PDFs reais lidos localmente;
  - suíte verde;
  - job de 70 páginas digitalizadas pelo menos 2× mais rápido na máquina de produção;
  - pico de memória medido para cada N.

### Fase 2 — Exportação sem OCR repetido (A06, A08, A28, A34)
- **Passos:**
  1. Compartilhar a extração entre X1 e X2 (−1/3 do tempo).
  2. Exportação no executor, com timeout, trava por job e semáforo; TTL renovado com teto.
  3. Só se você aprovar: gravar a extração no diretório do job (−2/3).
- **Critério:**
  - por página, as mesmas caixas de redação, o mesmo `RelatorioRedacao` e o mesmo veredito nos 3 PDFs;
  - no passo 3, a extração gravada e relida é idêntica à original.

### Fase 3 — Qualidade da detecção (A09, A10, A12, A13, A14)
- **Critério:**
  - recall por tipo no golden set (`tests/fixtures`) e no gabarito sintético igual ou maior em todos os tipos;
  - os falsos positivos novos são listados e aceitos por você;
  - os falsos positivos eliminados são contados com a sonda.

### Fase 4 — Verificação ampliada e rede (A11, A29, A15, A20, A18, A21)
- **Critério:**
  - PDFs sem esses canais saem iguais aos de hoje;
  - os casos novos são limpos ou reprovados;
  - depois do upgrade do pillow (com seu ok), suíte verde e equivalência do OCR mantida.

### Fase 5 — Frontend e polimento (A17, A30, A23, A22, A24–A27, A31–A33)
- **Critério:**
  - Frontend: para a mesma sequência de cliques, as mesmas decisões no corpo da exportação. Exige build do `dist` numa máquina com Node.
  - Backend: equivalência como na fase 1.
  - O `tesserocr` (A22) entra só com seu ok e com medição de recall.

### Estimativa no seu PC

Extrapolação a partir das proporções medidas aqui e do tempo que você relatou, para 70 páginas digitalizadas e 4 núcleos:

| | Hoje | Após a fase 1 | Após 2.1 | Após 2.3 |
|---|---|---|---|---|
| Job ("Extraindo texto…") | 1,5–2 min | ~30–50 s | = | = |
| Exportação | ~5–6 min (est.) | ~1,5–2,5 min | ~1–1,6 min | ~30–50 s |

---

## 5. O que não foi possível verificar, e por quê

1. **Seus PDFs reais:** não usei nenhum, pela regra de só usar dados sintéticos. Fonte, qualidade da digitalização e layout reais mudam os erros de OCR (o "@" lido como "Q" depende da fonte) e o recall.
2. **Seu hardware:** os números vêm de uma máquina de 4 núcleos e 3,4 GB, extrapolados pelo tempo que você relatou. O ganho do paralelismo depende dos núcleos e da RAM do seu PC, e não medi a memória de cada `tesseract.exe` rodando em paralelo.
3. **npm audit:** esta máquina não tem Node, e você não quer Node no PC do trabalho.
   - O pip-audit não está instalado, então usei o `uv audit`, que já vem no uv e é experimental. Ele mandou à base OSV só nomes e versões de pacotes.
4. **Frontend em execução:** não havia navegador automatizado, então memória e re-renders foram estimados lendo o código e por cálculo.
5. **Modelo `tessdata_fast` e `tesserocr`:** testá-los exigiria baixar ou instalar algo novo.
6. **Casos de PDF que não gerei:**
   - PDF marcado (tagged) com `/ActualText` ou `/Alt` contendo dado pessoal;
   - conteúdo em camada OCG desligada;
   - formulário XFA;
   - PDF pesquisável com camada invisível de OCR do scanner. Nesse caso provavelmente há detecção duplicada, porque a imagem também passa pelo OCR.
7. **Conteúdo fora do MediaBox:** confirmei que sobrevive, mas não testei se `apply_redactions` consegue removê-lo.
8. **Carga com vários usuários e pouca memória:** não fiz teste de carga. Só vi indiretamente o efeito da memória: as passagens de OCR da exportação ficaram 20–35% mais lentas que as do job.
9. **Bomba de memória de página gigante:** fiz só o cálculo.
10. **Antivírus (Defender) varrendo os temporários do pytesseract:** pode haver custo extra de E/S; não medi.
11. **Outras versões do Tesseract:** a identidade de saída com OMP=1 e threads foi verificada só na 5.4.0.

**Arquivos de apoio:** os scripts de medição e os resultados estão em
`C:\Users\Usuário\AppData\Local\Temp\claude\s\769830252072\scratchpad\bench\`.
- **Scripts:**
  - `gerar_fixtures.py`, `bench_pipeline.py`, `bench_ocr.py`, `bench_ocr_omp.py`;
  - `bench_vazamentos.py`, `fora_da_caixa.py`, `sonda_deteccao.py`, `bench_regex.py`;
  - `repro_tabela.py`, `orfao.py`, `perfil_exportacao.py`, `spawn_custo.py`.
- **Resultados:**
  - `res_*.json`, `vazamentos/resultado.json`, `perfil/*.txt`;
  - `uv_audit.txt` e `cobertura.txt`.

A pasta temporária pode ser apagada num reboot. Para guardá-los, posso copiá-los para `tools/bench/` na próxima etapa.

Durante a auditoria rodei a suíte com `pytest-cov`, que já é dependência do projeto. Apaguei em seguida o `.coverage` que ele criou na raiz; nenhum outro arquivo do projeto foi tocado.
