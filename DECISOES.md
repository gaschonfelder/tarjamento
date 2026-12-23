# Decisões de projeto

Registro das decisões que não dá para reconstruir lendo o código: escolhas de
biblioteca e licença, limitações aceitas de propósito, e o que ficou para
depois com o motivo. Cada seção corresponde a uma fase.

## Fase 2 — Extração de PDF

### 1. PyMuPDF (AGPL-3.0) para extração com posição por caractere

A extração de PDF usa **PyMuPDF** (`pymupdf`, licença AGPL-3.0), inclusive
para obter a *bounding box* de cada caractere via `get_text("rawdict")`.

O uso atual é **interno ao FUNSERV**: a ferramenta roda na própria
infraestrutura, sem distribuição e sem disponibilização a terceiros — cenário
fora do escopo que a AGPL regula.

Se o projeto vier a ser **compartilhado com outro órgão, virar serviço
externo, ou ser distribuído de qualquer forma**, reavaliar com o jurídico
antes. Nesse cenário a alternativa é **pikepdf** (licença MPL, mais
permissiva), com implementação própria da extração posicional — o pikepdf
não entrega bbox por caractere pronto, então esse é o custo da troca.

### 2. Extração página por página

A extração produz uma `PageExtraction` por página; o documento nunca é
concatenado num texto único antes da detecção. Os offsets de uma entidade
são sempre relativos à página, e `bboxes_for_span` só faz sentido dentro de
uma página.

Consequência aceita: **uma entidade partida entre duas páginas não é
detectada**. É limitação documentada, da mesma categoria do CPF quebrado por
linha na Fase 1 (`esperado_fase: 2` no golden set) — ambas dependem de
informação de layout que a Fase 1 não tinha e que a extração por página
ainda não recompõe.

### 3. Tabela por colunas posicionadas: reconstrução da fileira visual

Quando as células de uma tabela são posicionadas por coordenada (o modo como
a maioria dos geradores de PDF escreve tabela), o PyMuPDF segmenta **cada
célula como uma `line` separada** no `rawdict`, sem espaço entre elas e sem
nenhum sinal de que pertencem à mesma fileira. Sem tratamento, "Nome" e
"CPF" caem em linhas de texto distintas, e um rótulo em uma coluna nunca
ancora o valor na coluna ao lado.

O extrator reconstrói a fileira visual: funde `lines` **adjacentes na ordem
de extração** que satisfaçam as duas condições —

- **sobreposição vertical real** de `[y0, y1]` de pelo menos 50% da altura
  da menor `line` (não basta `y0` parecido, que pegaria linhas empilhadas
  com entrelinha apertada);
- **a mesma tolerância de fonte usada para linha única** (`_bordas_coincidem`,
  razão de ~2,7× medida entre 11pt e ~30pt), o que mantém título grande ao
  lado de corpo pequeno como linhas separadas.

As células fundidas são ordenadas por `x0` e unidas por um **espaço
sintético cuja bbox é o próprio vão** entre elas. Só se comparam `lines`
vizinhas, de propósito: um layout em duas colunas de texto corrido tem linhas
na mesma altura que não são fileira, e como o PyMuPDF emite cada coluna como
bloco inteiro, elas nunca ficam adjacentes.

Isso resolve a **âncora de contexto dentro da fileira** — rótulo e valor na
mesma linha de texto (`CPF: 529.982.247-25` a partir de duas células).
Referência: `_mesma_fileira` em `src/redator/pdf/extract.py` e os testes
`test_*_posicionad*` em `tests/test_pdf_extract.py`.

### 4. Limitação conhecida, não resolvida: cabeçalho de coluna

Cabeçalho de **coluna** — rótulo numa linha, valores nas linhas abaixo, o
padrão de `tests/fixtures/textos/doc_teste_1_tabela.txt` — **não é alcançado
pela janela de âncora**, que só olha o texto imediatamente anterior na mesma
linha reconstruída (ou na linha anterior, quando o valor abre a linha).

CPF é encontrado mesmo assim, pelo dígito verificador. Um tipo que dependa
**só** de âncora (RG numa coluna "RG", por exemplo) não seria detectado nesse
padrão. Fica para quando os detectores contextuais forem testados contra
tabela real e a frequência do problema puder ser medida — resolver exige que
a janela conheça a coluna, não só a linha, e isso é uma mudança no sistema
de âncoras, não na extração.

### 5. PDF sintético é bem-comportado demais

O PDF gerado pelo próprio projeto (`tests/fixtures/pdf/gerar_pdf.py`) tende a
esconder lacunas: espaços inseridos via texto literal chegam ao `rawdict`
como **caracteres reais**, com bbox e tudo, enquanto PDF real — e tabela por
coordenada em particular — frequentemente **não escreve espaço nenhum** e
posiciona o texto por deslocamento. Foi exatamente essa diferença que
escondeu o problema do item 3 até ele ser testado com células posicionadas.

Testar só contra PDF gerado pelo projeto pode, portanto, mascarar esse tipo
de falha. Isso reforça a necessidade de **validar contra PDF real do FUNSERV
(com dado fictício)** antes de considerar a Fase 2 encerrada.

### 6. Primeiro teste com PDF real

Documento: `FUNSERV_Ata_Conselho_Fiscal_DADOS_FICTICIOS_TESTE.pdf` — ata de
conselho fiscal com estrutura real do FUNSERV e dados fictícios, 4 páginas.
Fica em `tests/fixtures/pdf_manual/`, pasta **fora do controle de versão**
(coberta pelo `*.pdf` do `.gitignore`); o relatório abaixo é o registro do
que se viu, já que o arquivo não acompanha o repositório.

**Resultado.** `process_pdf` com todos os detectores da Fase 1 devolveu
**17 entidades corretas — 10 CPF e 7 EMAIL —, zero falso positivo e zero
falso negativo** nos padrões esperados. Os sete CPFs no formato
`(email, CPF 529.982.247-25)` saíram ancorados (`context='CPF'`, 0.99); os
e-mails, todos os sete, detectados. Foram corretamente ignorados: os três
nomes em texto corrido (ainda não há detector de NOME), os IPs `192.0.2.x`,
as coordenadas `-23.5000 / -47.4500`, o hash SHA-256 de 64 caracteres e o
identificador `TESTE-FUNSERV-2026-0001`. Páginas 1 e 2 sem nenhuma marca.

**Limitação identificada — mesma categoria do cabeçalho de coluna (item 4).**
A janela de âncora só enxerga a própria linha de texto (ou a anterior, quando
o valor abre a linha). Dois padrões de documento real ficam fora do alcance
de qualquer detector que dependa **só de âncora**, e não de DV:

- **cabeçalho de coluna** — rótulo numa linha, valores nas linhas abaixo;
- **bloco de assinatura** — nome numa linha, identificador sozinho na linha
  seguinte, sem rótulo nenhum. Foi o caso dos três CPFs restantes desta ata
  (`Assinatura fictícia` / `Nome do signatário` / `168.995.350-09`), que
  saíram com 0.95 e sem `context`.

CPF é resistente a isso porque tem DV e não depende de âncora para ser
aceito — os três do bloco de assinatura foram detectados normalmente. RG,
CNH e outros tipos sem DV forte, se aparecerem nesse padrão, **não seriam
detectados hoje**. Fica como pendência para quando o padrão aparecer com
frequência que justifique um **detector estrutural de bloco de assinatura**:
reconhecer nome + linha numérica curta logo abaixo e propagar uma âncora
sintética para ela.

**Achado positivo.** A regra de fronteira alfanumérica (Fase 1c,
`_ANTES`/`_DEPOIS` em `src/redator/detectors/_fronteiras.py`) generalizou
bem para o hash SHA-256 e para o identificador alfanumérico do documento
real, **sem nenhum ajuste**: nenhum dos dois disparou falso positivo de
CPF, CNH ou PIS por coincidência de dígitos. As corridas numéricas dentro
deles estão coladas a letras ou a `letra-`, e a fronteira as descarta antes
mesmo de o DV ser consultado.

## Fase 2.5 — OCR

### 1. Teste de degradação: o que sobrevive e o que quebra

Três imagens sintéticas do mesmo contrato fictício, em graus crescentes de
degradação de scanner/foto — rotação, ruído gaussiano, blur e recompressão
JPEG —, com CPF, CNPJ, RG, CEP, telefone e e-mail.

**Dígitos com pontuação sobrevivem bem**, mesmo no ruído forte: CPF, os dois
CEPs e o telefone saíram idênticos e ancorados nas três variantes. O dígito
verificador (CPF, CNPJ) ou o formato rígido (CEP, telefone) tolera pequeno
erro de leitura — há redundância suficiente para o candidato ainda fechar.

**O que quebra é caractere isolado de forma ambígua**, e quebra justamente
nos tipos que dependem de forma exata, sem DV para segurar:

- `@` lido como `&` derrubou o e-mail nas **três** variantes, inclusive na
  limpa (item 2);
- um espaço fantasma — `42 .815.739-6` em vez de `42.815.739-6` — derrubou o
  RG no ruído forte;
- `CNPJ` lido como `CNP)` fez o CNPJ perder a âncora, mas **não** a detecção:
  o DV segurou o número com 0,95 e `context=None`. É a demonstração mais
  clara do que o DV compra — tipo validado sobrevive a rótulo corrompido.

Nenhum falso positivo em nenhuma variante: a fronteira alfanumérica e o DV
seguraram fragmentos como `047/2026` e `no 450`.

### 2. Falso negativo silencioso de e-mail: `@` lido como `&`

O achado mais sério, e o motivo de ele ser sério não é a troca em si — é que
**a confiança do OCR não protegia dela**. Na variante de ruído leve a palavra
corrompida saiu com confiança **61, acima do limiar de 60**, então não entrou
em `low_confidence_words`. O e-mail simplesmente desaparecia: nem detectado,
nem sinalizado para revisão. Para uma ferramenta que prioriza recall, é a
pior falha possível — pior que um falso positivo, que ao menos aparece.

Corrigido com um **segundo detector**
(`_DetectorEmailOcrAmbiguo`, em `src/redator/detectors/contato.py`), ativo só
quando a origem é OCR, que aceita `&` onde o padrão estrito exige `@`. É
estritamente aditivo: os dois nunca casam o mesmo trecho, porque um exige o
caractere que o outro proíbe. Toda entidade que sai por essa via vem com
`confidence=0.5`, `requires_review=True` e `context="email_ocr_ambiguo"`,
**sempre e independentemente da confiança que o OCR reportou** — se um
caractere já veio trocado, os outros podem ter vindo também, e o padrão não
tem como ver isso.

O caminho de PDF nativo **não muda**. Ali um `&` no lugar de `@` é erro de
digitação do próprio documento, não degradação de leitura, e não deve ser
tratado como candidato a e-mail.

### 3. RG em origem OCR: sempre para revisão

RG não tem dígito verificador, e o teste mostrou que a sua forma quebra fácil
com ruído de imagem. Por isso, quando a origem é OCR, toda entidade de RG sai
com `requires_review=True` — **mesmo com casamento limpo e âncora presente**.

A confiança não muda: se o match foi limpo e ancorado, ela continua 0,99. O
que o campo sinaliza é **fragilidade estrutural do tipo naquela origem**, não
incerteza daquela detecção específica. São duas afirmações diferentes, e
misturá-las na confiança apagaria a informação de que o match foi bom.

CPF e CNPJ **não** recebem essa marca: o DV já é rede de segurança suficiente.
A lista está em `redator.detectors.TIPOS_FRAGEIS_EM_OCR` e hoje contém só o
RG.

### 4. `origem_ocr` é campo do dado, não parâmetro do chamador

`PageExtraction.origem_ocr` (default `False`) diz se o texto veio de OCR.
`TesseractEngine` e `extract_pdf_scanned` o marcam sozinhos, e `process_pdf`
o lê da própria página para repassar a `detect_all`.

A alternativa seria um parâmetro em `process_pdf`, e ela foi descartada de
propósito: esquecer de passá-lo desligaria silenciosamente as duas proteções
dos itens 2 e 3 — e a falha seria invisível, que é exatamente o tipo de
problema que essas proteções existem para evitar. Marcado no dado, não há
como processar texto de OCR e deixar de tratá-lo como tal.

## Fase 3 — API de revisão

> **Parcialmente substituída pela Fase 8.** RQ, Redis e WSL saíram: os itens
> 7 a 10 abaixo (testes com fakeredis, `SimpleWorker`, lock do scheduler,
> Redis no WSL) e a via agendada do item 3 ficam como registro histórico. A
> via de expiração na leitura (item 3), o armazenamento em disco (item 2) e
> a retentativa de remoção (item 11) continuam valendo. O item 1 também
> continua, mas "nenhuma autenticação" deixou de valer: há login quando o
> bind sai de loopback.

### 1. A API serve o valor real do dado, e isso define o resto

A interface de revisão mostra, no hover, o dado que está por baixo da tarja —
sem isso quem revisa não tem como julgar se a detecção está certa. Logo
`GET /documentos/{id}` devolve `texto_original` com CPF, e-mail e RG em texto
claro.

É decisão deliberada, e todas as restrições abaixo existem por causa dela:

- **nenhum CORS.** Não há `CORSMiddleware` no `app.py`, e acrescentar um é
  liberar que uma página de terceiro leia o conteúdo de um documento em
  revisão. Se algum dia a interface for servida de outra origem, a resposta é
  um proxy reverso na mesma origem, não uma lista de origens permitidas;
- **bind em `127.0.0.1` por default.** Rede interna exige `REDATOR_API_HOST`
  escrito à mão por quem opera, e `servir()` registra no log o que isso
  significa. Nunca `0.0.0.0` por conveniência;
- **`Cache-Control: no-store` em toda resposta.** Sem isso o dado
  sobreviveria ao TTL dentro do cache do navegador ou de um proxy, que é
  exatamente a retenção que o TTL existe para impedir;
- **nenhuma autenticação.** Fica de fora de propósito nesta fase: a API só
  escuta em loopback, e uma autenticação mal feita daria a sensação de
  proteção sem a proteção. Se o bind sair do loopback, autenticação passa a
  ser pré-requisito, não melhoria.

### 2. Armazenamento em disco, não dict em memória

A tarefa deixava a escolha aberta. O dict foi descartado por um motivo
estrutural, não de gosto: **a API e o worker RQ são processos diferentes**.
O worker escreve o resultado que a API precisa ler de volta, e um dict só
funcionaria se o processamento fosse síncrono — que é justamente o que a fila
existe para não ser.

Então cada job é um diretório sob `REDATOR_API_DIR` (default: um subdiretório
fixo do temp do sistema, **fora do repositório**), com `original.pdf`,
`estado.json` e, quando pronto, `resultado.json`.

**O texto extraído nunca é gravado.** Vive na memória do worker durante o
processamento e morre com ele. Era o maior volume de dado pessoal em repouso
e não havia razão para persistir — o que a interface precisa já está no
`resultado.json`, entidade a entidade.

**Limitação aceita:** não há bloqueio entre processos. As escritas são
atômicas (`os.replace`), então nunca se lê um JSON parcial, mas duas escritas
simultâneas no mesmo job resolveriam por última-a-escrever. Como cada job é
enfileirado uma única vez, o caso não ocorre hoje.

### 3. Expiração por duas vias, porque nenhuma basta sozinha

O TTL (default 30 min) é aplicado de duas formas ao mesmo tempo:

- **agendada** — `enqueue_in` marca `expirar_job` para o vencimento. Depende
  de `rq worker --with-scheduler`; sem o scheduler, o agendamento
  simplesmente nunca dispara, sem erro visível;
- **na leitura** — `Armazenamento.obter` destrói o que já venceu antes de
  responder, e o GET vira 404.

A segunda é a que garante que **nada vencido é servido**, mesmo com o
scheduler fora do ar. A primeira é a que garante que **nada abandonado fica
no disco**, para o job que ninguém mais lê. `purgar_expirados()` existe para
ser chamada por fora (cron, job periódico, mão) e cobre o mesmo buraco da
primeira sem depender do scheduler.

### 4. `job_id` validado por regex, porque vira nome de diretório

`job_id` é `uuid4().hex` e só é aceito nessa forma (`[0-9a-f]{32}`). A
validação não é cosmética: o id vira nome de diretório, e aceitar `..` ou
barra transformaria `GET /documentos/{job_id}` em leitura de caminho
arbitrário. Id malformado, job inexistente e job expirado devolvem todos
**404**, indistinguíveis de propósito.

### 5. OCR decidido pelo documento inteiro, não página a página

`extrair()` tenta `extract_pdf`; só se **todas** as páginas vierem sem texto
é que cai em `extract_pdf_scanned`. O critério é o documento inteiro porque
um PDF misto — capa digitalizada, miolo nativo — perderia o texto nativo se
fosse OCRado por causa da capa, e o OCR é ordens de grandeza mais caro.

**Consequência aceita:** num documento misto, as páginas que são só imagem
saem vazias. É da mesma família das limitações registradas na Fase 2 (itens 4
e 6): conhecida, medida e adiada até a frequência justificar o custo de um
critério por página.

### 6. Falha do worker vira estado, não exceção

`processar_documento` nunca propaga exceção: qualquer falha grava
`status=ERRO` com a mensagem no próprio job. Deixar a exceção subir mandaria
o job para a fila de falhas do RQ, onde a interface não o enxerga — e o
usuário veria o job parado em `PROCESSANDO` para sempre, que é pior que ver o
erro.

### 7. Testes sem Redis

A suíte usa um `rq.Queue` de verdade sobre `fakeredis`: o caminho de código
do RQ é o mesmo de produção, só o servidor é falso. Duas montagens, porque
as duas metades do assíncrono precisam ser observadas — `is_async=False` para
ver o resultado sem levantar worker, e `is_async=True` **sem worker** para
ver o estado que a interface enxerga entre o POST e o fim do processamento.

`enqueue_in` não executa em nenhuma das duas (o RQ o põe no
`ScheduledJobRegistry`, e quem dispara é o scheduler), então a expiração é
testada chamando `expirar_job` e `purgar_expirados` diretamente — que é
exatamente o que o scheduler faria.

### 8. Windows: o `Worker` padrão do RQ não roda, e a falha perde o job

Constatado ao subir a pilha de verdade nesta máquina, não em teste. O
`Worker` padrão do RQ isola cada job num processo filho criado com
`os.fork()`, que **não existe no Windows**. O worker sobe, escuta, aceita o
primeiro job e morre com
`AttributeError: module 'os' has no attribute 'fork'`.

O que torna isso pior que um crash comum: o job **já tinha saído da fila**
quando o worker morreu. Ninguém o reprocessa, e ele fica **preso em
`RECEBIDO` permanentemente** — a interface o mostra como "recebido, aguarde"
para sempre, sem erro em lugar nenhum. Não é o caminho do item 6: ali a
exceção é do processamento e vira `ERRO` visível; aqui o worker morre antes
de chegar ao nosso código, então não há quem escreva estado nenhum.

**Correção em ambiente Windows:** `--worker-class rq.SimpleWorker`, que
executa o job no próprio processo, sem fork.

**Custo aceito:** sem processo filho não há quem matar quando o
`job_timeout` (`TIMEOUT_PROCESSAMENTO`) estoura, e um job travado prende o
worker indefinidamente. **Em produção Linux usa-se o `Worker` padrão**, que
não tem essa limitação e faz o timeout valer de novo.

É diferença de ambiente de desenvolvimento, não de arquitetura: nada em
`redator.api` muda por causa disso.

### 9. O lock do scheduler do RQ falha em silêncio, e o TTL para de existir

O scheduler é quem dispara o que foi agendado — no nosso caso, o
`expirar_job` de **todo** job, ou seja, o TTL inteiro do item 3.

O lock do scheduler é adquirido **uma única vez, na subida do processo**, e
**a falha ao adquiri-lo é silenciosa**. Se um worker morre segurando o lock e
outro sobe antes de o lock expirar, o segundo worker **processa jobs
normalmente** e **nunca executa nada agendado** — sem erro, sem aviso, sem
nenhuma linha no log dizendo que o scheduler não subiu. Não há retentativa.

**O sintoma é uma falha de segurança, não de disponibilidade.** O TTL
configurado não dispara, e o dado pessoal **fica retido em disco além do
prazo prometido** — exatamente a retenção que o item 1 diz não existir. E
fica sem nenhum log de erro para denunciar: tudo parece saudável, os jobs são
processados, só a destruição nunca acontece.

Foi o que aconteceu aqui: o worker do item 8 morreu segurando o lock, o
substituto subiu 18 segundos depois, e jobs vencidos ficaram no disco
indefinidamente enquanto o worker parecia perfeito.

**Como verificar, sempre, ao subir o worker:** a linha

```
Acquired scheduler lock for redator
```

tem de aparecer no log da subida. **A ausência dela é o problema.** Se não
aparecer: mate todos os workers, espere o lock vencer (~1 min) e suba um só.

Vale registrar o que *não* é o problema: o scheduler **funciona no Windows**
(`RQScheduler` cai em `multiprocessing` com spawn quando não há fork).
Verificado com TTL de 60 s — o `expirar_job` agendado disparou e removeu o
diretório do disco sem nenhum GET envolvido, que é a prova de que a via
agendada trabalha sozinha. O que quase mascarou isso foi o lock órfão.

A via preguiçosa do item 3 (`Armazenamento.obter` destrói o vencido antes de
responder) continua sendo a rede de segurança: mesmo com o scheduler morto,
nada vencido chega a ser **servido**. O que se perde sem o scheduler é a
destruição do job que ninguém mais lê — e é por isso que as duas vias existem.

### 10. Redis local no Windows exige WSL2 com `redis-server` como serviço

Não há build oficial de Redis para Windows, e esta máquina não tem Docker
Desktop. O caminho é o WSL2 (Ubuntu), com `redis-server` instalado e
habilitado como serviço systemd.

O Redis fica em `127.0.0.1:6379` **dentro** do WSL e chega ao Windows no
mesmo endereço pelo encaminhamento de localhost do WSL2 — **sem abrir o
bind**. Isso não é detalhe de conveniência: um Redis sem senha guardando fila
de documento com dado pessoal não deve aceitar conexão de fora da máquina, e
`bind 0.0.0.0` faria exatamente isso.

Pegadinha operacional: **o WSL desliga sozinho quando fica ocioso e leva o
Redis junto**. O `systemctl enable` o traz de volta quando o WSL sobe, mas no
meio de uma sessão a conexão simplesmente cai.

Os passos exatos — instalação, verificação do alcance a partir do Windows, o
processo que segura o WSL aberto e os três comandos para subir a pilha —
estão no README, em **Desenvolvimento local: API, fila e worker**. Aqui fica
só o porquê; lá, o como.

### 11. Windows: `rmtree(ignore_errors=True)` pode não apagar nada, e ninguém saberia

Terceira falha silenciosa específica de Windows, na mesma família dos itens
8 e 9 (fork ausente, lock do scheduler): todas as três só aparecem rodando de
verdade nesta plataforma, e todas as três são silenciosas por padrão — o
sintoma é "tudo parece saudável" e o dado pessoal fica retido além do
prometido.

`Armazenamento.remover` apagava o diretório do job com
`shutil.rmtree(diretorio, ignore_errors=True)`. No Windows, `rmtree` pode
falhar mesmo com todo arquivo do nosso próprio código fechado corretamente
(`pymupdf.open` e o `anyio.open_file` do `FileResponse` de `/original` já
fecham em `finally`/`async with`) — o SO leva um instante a mais para
liberar o lock depois do `close()`, e nesse intervalo um antivírus ou
indexador que tenha aberto o arquivo para escanear pode segurá-lo por mais
alguns milissegundos. `ignore_errors=True` mascarava exatamente isso: a
função devolvia como se tivesse apagado — `not diretorio.exists()` também
dava `False` de forma consistente com "apaguei" — e o diretório inteiro
(PDF original incluso) ficava para trás, sem nenhum log denunciando.

Reproduzido de forma determinística (não é hipótese): abrir o
`original.pdf` de um job e chamar `remover` enquanto o handle está aberto
falha a apagar o diretório, silenciosamente, todas as vezes — e rodando a
suíte de testes em sequência (`tests/test_api.py`), isso batia em ~5-10% das
execuções de `test_job_vencido_nao_e_servido_mesmo_sem_scheduler` e de
`test_original_some_com_o_descarte`, cada uma abrindo e fechando o PDF (via
processamento síncrono ou via `/original`) pouco antes de o teste seguinte —
ou o próprio DELETE — tentar remover o mesmo diretório.

**Correção:** `_remover_com_retentativa` tenta `shutil.rmtree` (sem
`ignore_errors`) até 5 vezes com 0.1s entre tentativas — suficiente para a
folga do SO/antivírus, insuficiente para mascarar um problema de verdade. Se
o diretório ainda existir depois de esgotadas as tentativas, `remover`
levanta `ErroLimpeza` em vez de devolver um booleano que finge sucesso.

Cada chamador decide o que fazer com essa exceção, porque o significado é
diferente em cada caminho:

- `obter`/`ler_estado` (TTL vencido ou estado corrompido): o job já está
  logicamente morto — a resposta ao cliente é 404 de qualquer jeito. A
  exceção é capturada, vira **log crítico** (dado pessoal potencialmente
  retido além do TTL) e o job continua tratado como ausente. Não fazia
  sentido virar 500 aqui: quem pergunta por um job vencido não pode ver a
  diferença entre "nunca existiu" e "venceu", e uma falha de limpeza física
  não muda essa resposta.
- `DELETE /documentos/{id}`: o cliente pediu a destruição explicitamente —
  aqui fingir sucesso (204) seria pior que nos outros casos. Vira **500**,
  com log crítico, para o cliente saber que precisa tentar de novo.
- `purgar_expirados`: um job preso não entra na lista de removidos nem trava
  a varredura dos demais — fica para a próxima passada (ou para o próximo
  `obter`), e a falha é logada como crítica a cada tentativa malsucedida.
- `expirar_job` (o `expirar_job` do scheduler): a exceção **não é
  capturada** — sobe e o RQ marca o agendamento como falho no seu próprio
  registro, visível a quem opera. É background, sem cliente HTTP esperando;
  deixar o erro visível ali é melhor que inventar um retorno.

**Em produção Linux** o mesmo código de retentativa continua valendo — não é
específico de Windows, só *raramente necessário* lá, porque o SO libera o
lock de arquivo de forma mais previsível. Não custa nada mantê-lo: a
diferença é só quantas vezes, na prática, a segunda tentativa é chamada.

## Fase 3b — Perfil de redação

### 1. A decisão é só por tipo, e a exceção institucional ficou de fora

`redator.perfil` decide TARJAR ou PUBLICAR a partir de `PERFIL_PADRAO`, um
dict por `EntityType`. Três tipos são publicados — CNPJ, PROCESSO_CNJ e NOME —
e todo o resto é tarjado.

A exceção óbvia que **não** foi implementada: dado **institucional**. O
telefone da própria fundação no cabeçalho de um ofício é público, e deveria
sair publicado; hoje sai tarjado, igual ao celular de um cidadão. Ficou de fora
porque não há sinal que a sustente, e implementá-la sem sinal seria inventar
um.

### 2. Investigação: a `Entity` não tem como distinguir institucional de pessoal

Os campos de `Entity` são `type`, `start`, `end`, `text`, `confidence`,
`detector`, `validated`, `context` e `requires_review`. Nenhum carrega essa
informação, e os dois candidatos aparentes não servem:

- **`allowlist` do golden set é anotação de teste, não sinal de produção.**
  Existe só nos `.json` de `tests/fixtures/textos/` (o `doc_teste_1_oficio.json`
  marca CNPJ, CEP, telefone e e-mail da fundação como `allowlist: true`) e só é
  lido por `tests/test_golden_set.py`. Nenhum detector o produz; nenhum código
  em `src/` o conhece.
- **`context` é o rótulo da âncora, não uma classificação.** Medido no próprio
  ofício: o telefone precedido de `Telefone institucional:` sai com
  `context='Telefone'`; o telefone pessoal do contrato, precedido de
  `telefone`, sai com `context='telefone'`. A palavra decisiva é descartada no
  caminho — a âncora reconhece "telefone" e para ali. Classificar por
  `context` seria distinguir os dois pela **maiúscula**.

`tests/test_perfil.py::test_telefone_institucional_e_pessoal_sao_ambos_tarjados`
fixa essa ausência: os dois saem TARJAR, e o teste mostra que o rótulo está no
texto mas não chega à `Entity`. Se ele quebrar porque o institucional passou a
ser publicado, a primeira pergunta é de onde veio o sinal.

### 3. O caminho mais barato quando a exceção for retomada

O ofício já tem a pista literal: **`Telefone institucional:`**. Uma **âncora
composta** que reconheça esse rótulo específico (e seus pares —
`E-mail institucional:`, e o que mais aparecer em documento real) e gere um
**sinal próprio na `Entity`** — um campo novo, não `context` reaproveitado — é
a implementação mais direta. Com o sinal no dado, a regra entra dentro de
`decidir_acao`, antes da consulta ao perfil, e a assinatura não muda: é o mesmo
princípio de `origem_ocr` (Fase 2.5, item 4), marcado no dado para não haver
como esquecer de passá-lo.

`context` não deve ser o veículo, mesmo parecendo mais curto: ele alimenta a
confiança e a revisão, e misturar nele uma classificação faria o mesmo campo
responder a duas perguntas diferentes.

**Limite já visível dessa abordagem**, no mesmo ofício: o número aparece duas
vezes, e a segunda (`...ou pelo telefone (15) 3238-0000`) não tem rótulo
institucional nenhum. A âncora composta pegaria só a primeira. Propagar a
marca para outras ocorrências do mesmo valor no documento é uma segunda
decisão, com risco próprio — um número pessoal que coincida com um
institucional seria publicado junto —, e não deve vir embutida na primeira.

## Fase 4 — Redação real de PDF

### 1. `apply_redactions`: o default de `graphics` deixa forma vetorial sobreviver

> **Nota:** esta correção foi implementada e testada no commit anterior (`d7e063c`, limpeza de conteúdo — texto/imagem/gráfico/link); a menção aqui é recapitulação de contexto para o leitor entender o estado completo do módulo, não um achado novo da tarefa de limpeza de metadados.

Achado ao implementar, não hipótese de leitura de documentação. `redator.
redacao.redigir_pdf` marca cada entidade com `add_redact_annot` e aplica
`apply_redactions` por página — mas os três parâmetros dessa chamada
importam, e nenhum é o default do PyMuPDF:

- `images=PDF_REDACT_IMAGE_PIXELS` **é** o default, mas fica explícito de
  propósito: apaga só os pixels da imagem sob a área marcada, não a imagem
  inteira. Verificado com uma imagem de fundo 400×400 e uma redação de
  50×20 num canto — o resto da imagem sai intacto. Importa para o caso comum
  de um carimbo ou campo pequeno sobre uma página inteira digitalizada:
  `PDF_REDACT_IMAGE_REMOVE` faria a página toda sumir.
- `graphics=PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED`, e **não** o default
  (`REMOVE_IF_COVERED`) — aqui está o achado real. Reproduzido com o
  `redigir_pdf` de verdade: um retângulo desenhado exatamente nas mesmas
  coordenadas do bbox de um CPF (simulando uma tarja gráfica pré-existente,
  ou qualquer elemento decorativo posicionado sobre o texto) **sobrevivia**
  à redação com o default. `REMOVE_IF_COVERED` não considera bordas
  coincidentes como "cobertas" o suficiente — só forma estritamente contida
  com folga é removida. `REMOVE_IF_TOUCHED` resolve, ao custo de remover
  qualquer forma que apenas toque a área (mais agressivo). Para uma
  ferramenta cuja função é garantir que nada de dado pessoal sobreviva, esse
  é o lado seguro do erro.
- `text=PDF_REDACT_TEXT_REMOVE` é o comportamento central, sem ele não há
  redação — fica explícito só para os três aparecerem juntos.

**O que some de graça, sem parâmetro nenhum:** anotações que colidem com a
área marcada — inclusive um link (`/Annots` tipo `Link`) — são descartadas
por um mecanismo do PyMuPDF independente do `graphics`. Relevante para um
link de verificação (QR/URL) cuja área caia sob uma entidade tarjada.

`tests/test_redacao.py` tem os três testes que provam isso por inspeção
direta do PDF de saída (`get_drawings()`, pixel a pixel, `get_links()`), não
só por texto extraído — e o de forma vetorial falha de verdade se
`graphics` voltar ao default, não é teste vácuo.

### 2. Limpeza de metadados é incondicional, e cobre mais que os campos padrão

Adicionada como etapa dentro de `redigir_pdf`, depois das redações de
conteúdo e antes do save — não como módulo separado, e não como opção.

- **`/Info`, campos customizados inclusos.** Investigado antes de assumir:
  `doc.set_metadata({})` não edita campo por campo — com `/Info` já
  existente, ele substitui a referência inteira no trailer por `null`.
  Verificado gravando um campo fora do conjunto que `set_metadata` sequer
  sabe nomear (`doc.xref_set_key(info_xref, "CampoCustomizado", ...)`): ele
  desaparece do arquivo bruto depois do save com `garbage=4` — é o garbage
  collector do PyMuPDF descartando o objeto órfão, e cobre qualquer campo,
  não só os padrão. Não foi preciso varredura de xref adicional para `/Info`.
- **XMP**, ao contrário, recebeu a varredura: `del_xml_metadata()` cobre o
  caso referenciado pelo catálogo, mas um objeto `/Type /Metadata` solto
  (não referenciado dali) escaparia. A varredura de todo o xref, zerando
  qualquer objeto desse tipo, é a mesma técnica que `Document.scrub()` usa
  internamente — `scrub()` em si não foi adotado porque faz mais coisa fora
  de escopo (mexe em link, thumbnail, texto oculto).
- **`AcroForm` e todo widget — removidos por completo, nunca redigidos.**
  Decisão já tomada na fase de planejamento: um certificado de assinatura
  carrega nome e CPF do signatário em DER binário dentro do widget,
  invisível a qualquer extração de texto, e fora do alcance de
  `apply_redactions` (não é conteúdo de página). `page.delete_widget` em
  cada widget de cada página, mais a chave `/AcroForm` do catálogo anulada
  (`xref_set_key(..., "AcroForm", "null")` — mesma convenção que o próprio
  `scrub()` usa para `/Thumb`: o valor fica `null`, não a chave apagada, o
  que já basta para `is_form_pdf` virar `False`).
- **Anexos embutidos** e **JavaScript** (qualquer objeto `/S /JavaScript`
  em qualquer xref — ação de abertura, de campo, de widget) seguem o mesmo
  padrão de `scrub()`: sem exceção, sem parâmetro.

`RelatorioRedacao` ganhou quatro campos para auditoria
(`metadados_removidos`, `acroform_removido`, `anexos_removidos`,
`javascript_removido`). Registram o que **havia** e foi removido, não se o
passo rodou — ele sempre roda. `anexos_removidos == 0` significa "não havia
anexo", não "a limpeza falhou".

### 3. Optional Content (OCG/camadas): risco real, documentado, não tratado

Investigado a pedido explícito, para não passar batido. Uma camada
desligada por padrão (`doc.add_ocg(..., on=False)`) faz `page.get_text()` —
e portanto `extract_pdf`, e portanto todo detector deste projeto — devolver
texto vazio para o conteúdo daquela camada. Verificado empiricamente: o
mesmo texto, na mesma posição, aparece com a camada ligada e desaparece com
ela desligada.

A consequência é séria: uma entidade escondida numa camada assim **nunca
chega a ser detectada** — não é que a redação falhe nela, é que o pipeline
inteiro não a vê. O dado permanece no arquivo, alcançável por qualquer
leitor que ligue a camada, ou por um extrator de texto que (ao contrário do
PyMuPDF) ignore o estado padrão de OCG — o que muitos fazem.

**Por que não foi tratado agora:** nenhum PDF deste projeto — nem os
gerados pelo gerador de teste, nem os PDFs reais de ata/ofício usados na
suíte — usa Optional Content. Não há caso de uso real que justifique a
complexidade de "forçar todas as camadas ligadas antes de extrair para
detecção, mas preservar o estado original no resultado" (ou alternativa
equivalente) sem um documento real que precise disso. Fica registrado aqui,
não como lacuna silenciosa: se um PDF com camadas aparecer em produção,
`redigir_pdf` não é, hoje, defesa contra dado pessoal escondido nelas — e
`_verificar_optional_content` loga um aviso (nível `WARNING`) sempre que o
documento tem qualquer OCG, exatamente para essa lacuna não ficar muda.

### 4. Verificação pós-redação independente, e as três lacunas que ela expôs

`redator.verificacao.verificar_redacao` reabre o PDF de saída do zero e
procura o que sobrou em sete canais (texto, metadados, AcroForm, anexos,
JavaScript, Optional Content), sem parar no primeiro. `redigir_pdf` a chama
sozinho depois de salvar e devolve o resultado em
`RelatorioRedacao.verificacao`. Reprovado não apaga o arquivo (descartar é
de quem chama), mas cada vazamento vira log `CRITICAL`.

**Independência é regra de desenho, e virou teste.** A verificação não
importa nada de `redator.redacao` — `test_verificacao_nao_importa_nada_de_redacao`
lê o fonte e falha se isso mudar. O motivo apareceu na prática: a tarefa
pedia para reaproveitar a técnica de varredura de JavaScript da redação, e
essa técnica é justamente a que tem ponto cego. Reaproveitá-la teria deixado
a verificação cega ao mesmo bug. As técnicas de detecção são, de propósito,
diferentes e mais amplas que as de remoção.

**As três lacunas em `redacao.py`, todas verificadas com `redigir_pdf` real:**

1. **JavaScript inline sobrevive.** A remoção procura objetos cujo `/S` é
   `/JavaScript` no nível do xref. Uma ação aninhada em outro dicionário (ex.:
   o `/AA` de uma página) não é xref próprio, escapa, e o relatório ainda diz
   `javascript_removido=False`. A verificação lê o fonte de todo objeto e acusa
   `/JS` com conteúdo, onde quer que esteja.
2. **Anexo por anotação `FileAttachment` sobrevive.** A remoção limpa o name
   tree de anexos (`embfile_*`); a anotação é outro mecanismo, e
   `embfile_count()` dá zero com ela presente. O critério literal "`embfile_count()
   == 0`" aprovaria o documento. A verificação checa os dois.
3. **`/Info` dentro do catálogo sobrevive.** Fora do lugar padrão (que é o
   trailer), mas o MuPDF grava ali `/Producer` em todo PDF que cria — toda
   fixture do gerador tem. `doc.metadata` não enxerga, e a limpeza não o toca.
   Hoje só carrega a assinatura da biblioteca, não dado do documento. A
   verificação tolera `/Producer` sozinho ali (acusar seria falso positivo em
   todo PDF gerado pelo PyMuPDF) e acusa qualquer outra chave.

**Não corrigidas nesta tarefa**, que era de verificação: ficam acusadas, não
silenciosas. Um documento real com qualquer uma delas sai de `redigir_pdf`
com `verificacao.aprovado == False` e log `CRITICAL`. Os testes dessas três
verificam `verificar_redacao` direto sobre PDF montado à mão, e não via
`redigir_pdf` — assim não codificam o bug da redação e não quebram quando ele
for corrigido.

**Limites do canal de texto, aceitos:** só se acusa o que um detector
reconhece (meio CPF cortado por uma caixa mal posicionada não casa com
detector nenhum), e só entidade que corresponde a uma esperada TARJAR (mesmo
tipo e mesmo texto sem separador). A correspondência ignora página e posição
de propósito: o mesmo dado pessoal achado em qualquer página é vazamento.

**Os testes não são vácuos — conferido por sabotagem.** Cada um dos canais,
mais o filtro de PUBLICAR, a regex de JS e a checagem de `FileAttachment`,
foi anulado um de cada vez no código da verificação: todas as nove sabotagens
quebraram ao menos um teste. Os dois PDFs manuais da ata (`pdf_manual/`) saem
aprovados, com 17 entidades tarjadas cada.

## Fase 5 — Exportação

`POST /documentos/{job_id}/exportar` fecha o ciclo: detecção → revisão
humana → `redigir_pdf` (Fase 4) → download. Recebe a decisão final
(`TARJAR`/`PUBLICAR`) de cada entidade, redige de verdade e devolve o PDF —
ou 500, se a verificação pós-redação reprovar.

### 1. O servidor nunca persistiu um `Entity` — e não passou a persistir

`EntidadeResponse` (o que a interface recebe) não carrega `start`/`end`: são
offsets de um texto extraído que também nunca é gravado (ver Fase 3,
"Armazenamento"). Sem eles não dá para montar o `EntidadeComAcao` que
`redigir_pdf` espera.

A alternativa óbvia — guardar o `Entity` inteiro em `resultado.json` — foi
descartada: persistir offsets de texto ao lado do PDF é mais superfície para
o mesmo dado pessoal ficar em repouso, exatamente o que a Fase 3 evitou ao
não gravar o texto extraído.

Em vez disso, o endpoint reprocessa `original.pdf` do zero — mesmo
`extrair` (roteamento nativo/OCR), mesmos `TODOS_DETECTORES` — e zipa o
resultado fresco com os `EntidadeResponse` armazenados, posição a posição.
Determinístico sobre um arquivo imutável, isso recupera o `Entity` de cada
id sem o servidor ter guardado um único. A premissa (mesmo tamanho, mesmo
tipo por posição) é validada antes de usar: uma divergência vira `RuntimeError`
(500), nunca um mapeamento silenciosamente errado — errar por excesso de
cautela aqui é a única opção aceitável, dado o que está em jogo.

### 2. Tarja manual: bbox direto, sem span de texto

Uma tarja desenhada à mão na interface não tem detector por trás — o
servidor nunca viu essa área, e não há offset de texto para pedir a
`bboxes_for_span`. `redigir_pdf` ganhou um parâmetro novo,
`redacoes_manuais_por_pagina: dict[int, list[BBox]]`, aplicado no MESMO laço
por página e no MESMO `apply_redactions()` das entidades reais — não um
segundo passo sobre o arquivo já salvo. Importa para a verificação: ela roda
uma vez, no final, sobre o estado verdadeiramente final da página, não sobre
um resultado intermediário que um passo manual subsequente poderia
corrigir ou vazar.

O contrato de `POST .../exportar` reflete isso: uma decisão cujo
`entidade_id` não está no resultado original só é aceita com `bboxes`
— é a única informação que torna aquela área legítima para o servidor.
Sem `bboxes`, 400 (não há área para redigir), nunca um default.

### 3. Falta de decisão nunca vira default

Toda entidade do resultado original precisa de uma decisão explícita no
corpo da requisição. A omissão vira 400 com a lista de quais — nunca
`PUBLICAR` por default (esconderia decisão jamais tomada) nem `TARJAR` por
default (poderia apagar algo que o revisor queria manter, silenciosamente).
Omissão pode significar "esqueceu de revisar"; não é seguro adivinhar qual.

### 4. Aprovar é servir; reprovar não apaga nem destrói

`RelatorioRedacao.verificacao.aprovado == False` vira 500 com o vazamento,
e o arquivo redigido continua no disco, e o job continua vivo — permite
nova tentativa ou inspeção. Só uma exportação APROVADA aciona a destruição
do job, via `BackgroundTask` anexado ao `FileResponse`: roda depois de os
bytes serem enviados, então "servido com sucesso" e "destruído" ficam na
ordem certa. Consequência deliberada: o endpoint só funciona uma vez por
job — uma segunda chamada encontra 404, como qualquer job que não existe
mais.

### 5. Limitação herdada, não nova: `redigir_pdf` e OCR

`redigir_pdf` sempre extrai a entrada com `extract_pdf` (nativo), nunca com
OCR, independente de como as entidades foram originalmente detectadas. Um
job cujo documento só tem texto via OCR (ver Fase 2.5) teria offsets que não
batem com essa extração nativa — bboxes vazias, nada marcado para redação.
Não é uma lacuna nova desta fase: já existia em `redigir_pdf`. Mas o
endpoint de exportação é o primeiro chamador que pode receber, na prática,
um job desses. A rede de segurança já existe e não precisou de código novo:
a entidade que "deveria" ter sumido continua detectável no arquivo de
saída, `verificar_redacao` a encontra de novo, `aprovado` vira `False`, e o
endpoint devolve 500 em vez de servir um PDF com dado pessoal ainda
presente. Falha de forma segura; não foi verificado com um PDF escaneado
real neste ciclo, por falta de caso de uso — fica registrado, não silencioso,
igual ao tratamento dado a OCG.

## Fase 6 — Tarja parcial de CPF (padrão DOU)

> **Substituída pela Fase 7.** A tarja parcial descrita aqui não vale mais:
> o CPF passou a ser tarjado por inteiro. A seção fica como registro do que
> foi feito e por quê. Os itens 3 e 4 (`CPF_MASCARADO` sem redação
> automática e a exceção correspondente na verificação) continuam valendo.
>
> **Restaurada, na prática, pela Fase 9.** A geometria descrita aqui voltou;
> a verificação ganhou uma conferência que esta fase não tinha.

Um CPF (só o tipo `CPF`, não `CPF_MASCARADO`) passa a receber, por padrão,
tarja parcial — os 3 primeiros e os 2 últimos dígitos ocultos, os 6 do meio
e a pontuação preservados como texto extraível — em vez da tarja total que
todo `TARJAR` recebia até aqui. Todo outro tipo continua com tarja total,
sem mudança.

### 1. Uma função só, usada na prévia e na redação real

A geometria mora em `redator.pdf.pipeline.bboxes_for_entity`: para CPF em
origem nativa, uma caixa por dígito das pontas (`redator.masking
.cpf_char_indices_to_hide`, que compartilha com `mask_cpf` a mesma constante
de "quais dígitos ficam ocultos" — a regra existe uma vez só); para todo
resto, o span inteiro via `bboxes_for_span`, como antes. A mesma função
alimenta `redator.api.jobs._converter` (a prévia que a interface mostra) e
`redator.redacao.redigir_pdf` (a redação real): o revisor vê exatamente o
que vai sair no arquivo final, sem as duas metades poderem divergir por
estarem implementadas duas vezes.

### 2. OCR: limite estrutural, não lacuna esquecida

`bboxes_for_entity` só aplica o padrão parcial quando
`PageExtraction.origem_ocr` é `False`. Em origem OCR a granularidade de
`extract_pdf_scanned` é por PALAVRA — toda `CharBox` de um CPF reconhecido
carrega a mesma caixa, a da palavra inteira —, e não há como isolar 5 de 11
dígitos dentro dela. O CPF cai no mesmo caminho de qualquer outro tipo
(span inteiro) nesse caso. Testado diretamente em `bboxes_for_entity` com
uma `PageExtraction` montada à mão reproduzindo essa granularidade — não há
como exercitar isso através de `redigir_pdf`, porque esse módulo sempre
extrai a entrada com `extract_pdf` nativo (ver Fase 5, item 5); uma entidade
de origem OCR nunca chega a `redigir_pdf` com offsets que batam.

### 3. `CPF_MASCARADO`: excluído do mecanismo, não do perfil

Cogitado e descartado: mudar `PERFIL_PADRAO[CPF_MASCARADO]` de `TARJAR`
para `PUBLICAR`. Rejeitado porque já existia um teste (`test_perfil.py
::test_cpf_mascarado_e_tarjado`) documentando a decisão jurídica oposta —
"o que sobra de um CPF mascarado ainda identifica, junto com o nome" — e
`test_so_tres_tipos_sao_publicados` trata qualquer novo tipo em PUBLICAR
como algo que "tem que aparecer" ali, de propósito, para uma mudança dessas
nunca ser silenciosa. `CPF_MASCARADO` continua, corretamente, `TARJAR`: o
dado É sensível. O que muda é só o MECANISMO — `redigir_pdf` nunca desenha
nada sobre ele, mesmo com `acao == TARJAR`, porque não há como reforçar o
padrão DOU sobre um valor que já chegou com pontas ou meio faltando, sem
saber ao certo o que é dígito original e o que já é máscara. Fica contado à
parte (`RelatorioRedacao.total_cpf_mascarado_sinalizados`) — nem tarjado nem
publicado, porque nenhuma das duas contagens descreveria o que aconteceu.

Sinalização: `_DetectorCpfMascarado.detect` (``redator.detectors.contato``)
força `requires_review=True` em toda ocorrência, sem exceção — mesma técnica
já usada por `_DetectorCep` e `_DetectorEmailOcrAmbiguo` no mesmo módulo. Na
interface, `aparenciaDe` (`state/revisao.ts`) checa o tipo `CPF_MASCARADO`
ANTES de `requiresReview`: sem isso, toda ocorrência cairia no amarelo
genérico de "revisão", indistinguível de um CEP de baixa confiança ou um
tipo frágil de OCR — o revisor perderia justamente o motivo específico
("isto já veio mascarado, o mecanismo automático não mexeu"). Cor nova
(roxo, `--tarja-mascarado`), para não colidir com o azul já usado por tarja
manual nem com o âmbar de revisão genérica.

### 4. A verificação precisou de uma exceção, e só essa

`CPF_MASCARADO` com `acao == TARJAR` sobrevive intocado por contrato — e
`verificar_redacao` reabre o resultado e re-detecta do zero, então SEMPRE
encontraria essa mesma entidade de novo. Sem uma exceção explícita, todo
documento com um CPF mascarado sairia reprovado (500 no endpoint de
exportação), mesmo funcionando exatamente como projetado. `_verificar_texto`
exclui `CPF_MASCARADO` do conjunto `proibidas` que constrói — a mesma lista
contra a qual toda entidade re-detectada é comparada. A exclusão é estreita:
só afeta a chave `(CPF_MASCARADO, texto)`; um CPF de verdade (`CPF`) que
vazasse do lado continua sendo pego normalmente, e há teste provando isso
(`test_cpf_mascarado_nao_esconde_vazamento_de_cpf_real_ao_lado`) — a mesma
verificação, no mesmo documento, reprova o CPF real e aprova o mascarado ao
lado. Testado por sabotagem (removendo a exclusão e confirmando que o teste
positivo quebra): sem o filtro, `test_cpf_mascarado_intocado_nao_e_vazamento`
falha com `aprovado=False`, confirmando que o teste não é vácuo.

O outro lado — a tarja PARCIAL de um CPF comum não causar falso vazamento —
não precisou de nenhuma mudança em `verificar_redacao`. O que sobra depois
de remover 5 de 11 dígitos (6 soltos + pontuação) não fecha a chave
`(CPF, texto_original_de_11_dígitos)` que `proibidas` guarda — e nenhum
detector reconhece um trecho de 6 dígitos soltos como CPF ou CPF_MASCARADO
novo, então a re-detecção nem chega a produzir uma entidade ali. Ausência de
candidato é ausência de correspondência, e ausência de correspondência já
era, antes desta fase, o critério correto de sucesso.

## Fase 7 — CPF tarjado por inteiro (revoga a Fase 6)

> **Substituída pela Fase 9, só quanto ao CPF.** O CPF voltou a ter tarja
> parcial (`***.456.789-**`) em PDF nativo. A seção fica como registro. O que
> não diz respeito à geometria do CPF continua valendo: `CPF_MASCARADO` sem
> redação automática (item 3) e o perfil sem mudança.

Todo CPF (tipo `CPF`) é tarjado por inteiro: os 11 dígitos, os pontos e o
hífen. Vale em PDF nativo e em OCR, seja qual for o papel da pessoa no
documento. A tarja parcial no padrão DOU da Fase 6 deixa de existir.

### 1. Por quê: decisão do DPO

É decisão do DPO e vale como política do projeto. Ela é mais conservadora
que o mínimo da CGU 295/2020: em vez de preservar os 6 dígitos do meio, não
sobra nada do CPF no documento publicado. A escolha é jurídica, não técnica.
A tarja parcial funcionava como projetado (Fase 6) e saiu por mudança de
política, não por defeito.

### 2. O que mudou no código

- `redator.pdf.pipeline.bboxes_for_entity` devolve `bboxes_for_span`, o
  span inteiro, para todo tipo. Ela continua como ponto único de geometria,
  usado pela prévia (`redator.api.jobs._converter`) e pela redação
  (`redator.redacao.redigir_pdf`). Por isso as duas mudaram juntas e não têm
  como divergir: o revisor vê o CPF inteiro tarjado, e é isso que sai no
  arquivo.
- `redator.masking` (`mask_cpf`, `cpf_char_indices_to_hide`) foi removido.
  Só a tarja parcial o usava. A detecção de `CPF_MASCARADO` tem regex própria
  em `redator.detectors.contato` e nunca dependeu dele.
- `redator.verificacao` não mudou de lógica, só de docstring. O conjunto
  `proibidas` já guardava o texto do CPF inteiro, e agora nada dele sobra
  para ser re-detectado. A verificação continua sem importar nada de
  `redator.redacao`.

### 3. O que NÃO mudou

- **`CPF_MASCARADO`** (CPF que já chega mascarado no documento original)
  continua sem redação automática, só sinalizado com `requires_review=True`
  (Fase 6, itens 3 e 4). É uma exceção consciente à regra "CPF sempre
  inteiro": o que sobra visível de um CPF já mascarado sai como está, a menos
  que o revisor desenhe uma tarja manual por cima. Fica mantida por decisão
  explícita, não por esquecimento.
- **O perfil** (`PERFIL_PADRAO`): CNPJ, PROCESSO_CNJ e NOME são publicados,
  e todo o resto é tarjado, EMAIL incluso. O telefone continua sem exceção
  institucional (Fase 3b).

### 4. Testes

Os testes que fixavam o padrão DOU foram invertidos, e os de `mask_cpf` e
`cpf_char_indices_to_hide` foram removidos junto com as funções. A cobertura
nova prova, lendo o texto extraído do PDF de saída, que nada do CPF
sobrevive: nem o valor completo, nem os 6 dígitos do meio, nem a pontuação.
Os casos cobertos são texto simples (`test_redacao.py`), célula de tabela
posicionada (`test_redacao.py` e `test_pdf_pipeline.py`) e o download pela
API (`test_exportar.py`). Também prova que a prévia da API devolve uma única
caixa, igual ao span inteiro do CPF, em origem nativa e em origem OCR
(`test_api.py`; o OCR roda com motor falso, sem Tesseract).

O caminho OCR é coberto na geometria e na prévia, não na redação: como já
registrado na Fase 5 (item 5), `redigir_pdf` sempre extrai em modo nativo, e
um job só de OCR continua reprovando na verificação. Isso é falha segura, e
esta fase não muda esse comportamento.

## Fase 8 — Processo único para a rede interna

Objetivo: uso interno na rede da FUNSERV, num PC ou servidor Windows, sem
tecnologia de terceiros para operar. Agora é um servidor só (`redator-serve`),
sem Redis, sem WSL, sem RQ, sem Docker e sem Node em produção. Os colegas
acessam pelo navegador.

### 1. Fila: um processo filho por job, sem Redis

`redator.api.executor.ProcessadorEmProcessos` substitui RQ + Redis. O upload
põe o `job_id` numa fila em memória e responde 202. `REDATOR_MAX_JOBS`
threads despachantes (padrão 2) tiram da fila. Cada uma cria **um processo
filho por job**, por *spawn*, e espera com `join(timeout)`.

- **Por que processo, e não thread nem `ProcessPoolExecutor`:** é a única
  forma de encerrar um job travado. Uma thread não pode ser morta, e o pool
  só derruba todos os processos de uma vez. Estourado o
  `REDATOR_TIMEOUT_JOB` (padrão 600 s), o filho recebe `terminate` e, se
  preciso, `kill`. No Windows o timeout passa a valer, coisa que o
  `SimpleWorker` da Fase 3 (item 8) não conseguia.
- **Nada fica preso em silêncio.** Timeout, crash nativo e código de saída
  diferente de zero viram `ERRO`, gravado de fora por `jobs.marcar_erro`.
  Isso fecha o caso da Fase 3, item 8: o job preso em `RECEBIDO` para sempre,
  sem erro em lugar nenhum.
- **Reinício:** a fila é em memória e morre com o servidor. Na subida,
  `jobs.recuperar_interrompidos` marca como `ERRO` todo job em `RECEBIDO` ou
  `PROCESSANDO`, e o usuário reenvia. Reprocessar sozinho foi descartado,
  porque o PDF pode ter sido o que derrubou o servidor.
- **Spawn:** o filho reimporta só `redator.api.jobs`. `processar_documento` e
  `Config` são picklable, e `Config` não carrega a senha. Verificado também a
  partir do `redator-serve.exe` real gerado pelo uv, não só pelo pytest.
- **O estado continua no disco** (`estado.json` e `resultado.json`, com
  escrita atômica), como na Fase 3. O servidor só guarda em memória quais
  filhos estão em andamento.
- **Limitação aceita:** a exportação continua síncrona, numa thread do
  servidor. Ela é rápida em PDF nativo. Num job de OCR ela refaz o OCR antes
  de reprovar (Fase 5, item 5), sem timeout que a encerre.

### 2. Uma instância por pasta de jobs

Uma trava exclusiva do sistema operacional em `<REDATOR_API_DIR>\.instancia.lock`
(`redator.api.instancia`) impede uma segunda instância sobre a mesma pasta.
A recusa vem **antes** da recuperação de jobs e da purga; sem isso, a
segunda instância marcaria como erro os jobs em andamento da primeira. A
trava some sozinha se o processo morrer, sem lock órfão.

### 3. Mesma origem: API em `/api`, interface servida pelo próprio servidor

A API passou para `/api/...`. O que não é `/api` vem de `frontend/dist`
(`StaticFiles`, com fallback para `index.html`, nunca para `/api`). O build
da interface já chamava `/api`, então funciona sem mudança. Em
desenvolvimento, o proxy do Vite deixou de reescrever o caminho (uma linha a
menos em `vite.config.ts`). Continua sem CORS nenhum.

### 4. Login padrão: HTTP Basic com uma credencial comum

- O login vale para TODAS as rotas, API e estáticos, e é feito por um
  middleware (a "portaria") em `redator.api.app`. A comparação usa
  `secrets.compare_digest`, sempre nas duas partes, para o tempo de resposta
  não revelar qual delas errou.
- A credencial vem de `REDATOR_USUARIO` (padrão `redator`) e
  `REDATOR_SENHA`. A senha não entra em `Config`, em log, em `repr` nem no
  processo filho.
- **Fora de loopback sem senha, o servidor não sobe** (código de saída 2), e
  `criar_app` também recusa. Há uma segunda camada: sem senha, a portaria
  devolve 403 a qualquer IP que não seja loopback. Isso cobre quem suba o
  app por fora do `redator-serve`.
- A estrutura está pronta para usuários individuais ou AD:
  `redator.api.acesso` separa a credencial esperada (`Acesso`), a leitura
  da requisição (`ler_basic`) e a conferência (`autenticar`, que devolve um
  `Usuario`). Não há cadastro de usuários.

### 5. Log em arquivo, sem nada que identifique documento

O log usa `RotatingFileHandler` em `REDATOR_LOG_DIR` (padrão
`%LOCALAPPDATA%\redator\logs`). Ele registra acesso (IP, método, rota sem
query string, status, duração), login recusado (só data, hora, IP e rota),
upload, exportação, reprovação da verificação, limpeza e todo `CRITICAL`.

O filtro `MascaraJobId` encurta qualquer `job_id` para 8 caracteres em
**toda** linha, tracebacks inclusive, porque o `job_id` funciona como
credencial de acesso ao documento. O access log do uvicorn fica desligado,
já que registraria o caminho inteiro.

A reprovação da verificação deixou de gravar `vazamento.detalhe` no log
(`redacao.py`). O detalhe pode trazer conteúdo do documento (o nome de um
anexo embutido, por exemplo); ele continua indo na resposta 500 para quem
revisa.

### 6. Limpeza de temporários

- Os jobs ficam em `%LOCALAPPDATA%\redator\jobs`: fora do `%TEMP%` e com o
  ACL do perfil de quem roda o servidor. `C:\ProgramData` foi evitado de
  propósito: pasta criada lá herda leitura para todo usuário local.
- `purgar_expirados` roda na subida e a cada `REDATOR_PURGA_SEGUNDOS`
  (padrão 300), numa thread do servidor. Ela substitui a expiração
  agendada pelo scheduler do RQ (Fase 3, itens 3 e 9). A remoção na leitura
  continua.
- A retentativa de `rmtree` e o `CRITICAL` quando ela falha (Fase 3, item 11)
  não mudaram, e agora o `CRITICAL` vai para o arquivo de log.

### 7. Upload sem carregar o arquivo na memória

O limite continua em 50 MB (`REDATOR_API_MAX_BYTES`). Agora ele é aplicado
**antes de ler o corpo**:

- `app.LimiteDeCorpo` devolve 413 sem ler nada quando o `Content-Length`
  declarado passa do teto. Sem `Content-Length`, conta os bytes conforme
  chegam e interrompe no pedaço que estoura.
- O endpoint confere o tamanho exato e a assinatura de PDF, e **copia** o
  temporário do multipart para o diretório do job em pedaços. Antes, o
  arquivo inteiro era montado em `bytes` na memória.

### 8. Pendências registradas

Não foram feitas nesta fase, e a ferramenta não deve ir além da rede interna
sem elas:

- **HTTPS.** Sem ele, usuário, senha, PDF e valores detectados trafegam em
  claro na rede interna. A saída provável é um certificado interno da TI
  (uvicorn com `ssl_certfile`/`ssl_keyfile`, ou um proxy reverso na mesma
  origem).
- **Usuários individuais ou AD.** Hoje há uma credencial comum, e o log só
  identifica o IP, sem trilha por pessoa.
- **Rate limit**, inclusive contra tentativa de senha por força bruta (hoje
  as tentativas só são registradas).
- **Limite de upload revisto para a realidade dos documentos.** Os 50 MB e o
  limite de jobs simultâneos são palpite, não medida.
- **Revisão jurídica da licença AGPL do PyMuPDF** (Fase 2, item 1). A
  disponibilização a colegas na rede interna continua sendo uso interno, mas
  a avaliação deve ser confirmada pelo jurídico antes de qualquer uso além
  disso.

## Fase 9 — CPF com tarja parcial (reverte a Fase 7 quanto ao CPF)

Um CPF (tipo `CPF`) em PDF nativo sai como `***.456.789-**`. Os 3 primeiros
e os 2 últimos dígitos são removidos do conteúdo e cobertos de preto; os 6
do meio e a pontuação ficam como texto extraível. Nenhum asterisco é
escrito: no texto extraído sobra só `.456.789-`. Em origem OCR o CPF
continua tarjado inteiro. Tudo o mais das Fases 7 e 8 permanece: perfil,
`CPF_MASCARADO`, executor sem Redis, login, log, limpeza, porta 8731 e a
interface estática.

### 1. Por quê

É decisão do DPO, com base no Manual de Pseudonimização da FUNSERV (junho
de 2026, item 2.5) e na cartilha de proteção de dados. Ela substitui a
política mais conservadora da Fase 7 (CPF sempre inteiro), que fica como
registro.

### 2. Geometria: o mecanismo da Fase 6, de volta

`redator.pdf.pipeline.bboxes_for_entity` volta a devolver, para CPF em
origem nativa, só as caixas dos dígitos de índices 0, 1, 2, 9 e 10 dentro
dos 11 (`redator.masking.cpf_char_indices_to_hide`). Para CPF de OCR
devolve o span inteiro, como fallback conservador: a granularidade é por
palavra, e não há como isolar 5 dígitos dentro dela.

A função continua sendo o ponto único usado pela prévia
(`jobs._converter`) e pela exportação (`redigir_pdf`), que não têm como
divergir. Do `masking.py` da Fase 6 voltou só `cpf_char_indices_to_hide`;
`mask_cpf` não voltou, porque nada o usa.

### 3. Verificação: uma conferência que a Fase 6 não tinha

Na Fase 6, a verificação só reprovava se o CPF completo fosse re-detectado
(Fase 6, item 4). Um dígito das pontas que escapasse da tarja (sobrando
`9.982.247-`, por exemplo) não fecha CPF nenhum, e o documento era aprovado.

Agora `redator.verificacao._restos_de_cpf` procura, no texto do resultado,
o trecho do meio de cada CPF esperado TARJAR (`.982.247-`). Ela reprova se
houver um dígito colado antes dele ou depois do hífen, na mesma linha, com
ou sem espaço no meio.

- Um número na linha seguinte não conta. O trecho do meio ausente é aceito,
  porque o CPF foi tarjado inteiro (caminho OCR).
- Erra para o lado seguro: o mesmo trecho colado a outro número em outro
  lugar também reprova.
- A regra de quais dígitos ficam visíveis é reescrita dentro de
  `verificacao.py`, sem importar `masking` nem `redacao`. A independência
  da Fase 4 (item 4) continua.
- Um CPF que voltou inteiro é acusado uma vez só, pela re-detecção; a
  conferência de resto pula o trecho que a re-detecção já acusou.

Testado por sabotagem: com a conferência desligada, os 5 casos de dígito
escapado montados à mão e a redação real sabotada (suprimindo a caixa de
cada um dos 5 dígitos, um de cada vez) passam a ser aprovados, e os testes
quebram.

### 4. CPF_MASCARADO: sem conflito

O resto `.982.247-` não casa com o detector de `CPF_MASCARADO`, que exige
caracteres de máscara. Um `***.982.247-**` que já chegou assim continua
fora da cobrança da verificação, e fora da conferência de resto, que só
olha o tipo `CPF`.

## Fase 10 — CNH deixa de ser detectada

Saíram o detector de CNH, o validador `is_valid_cnh`, o tipo
`EntityType.CNH` (o enum passa de 19 para 18 tipos), a entrada em
`PERFIL_PADRAO` e as âncoras de contexto de CNH ("CNH", "Registro CNH",
"carteira (nacional) de habilitação", "habilitação"). O frontend não
referenciava CNH, então o build existente continua válido. Os registros
anteriores que citam CNH (Fase 2, item 6) ficam como estão.

### 1. Por quê

É decisão do DPO, por dois motivos:

- **Confusão de tipo.** O número de CNH tem 11 dígitos, como o CPF e o PIS,
  e cerca de 9% das CNHs fecham também o dígito verificador de CPF e 10% o
  de PIS. Sem rótulo, a resolução de sobreposição desempatava pelo nome do
  tipo (`"CNH" < "CPF" < "PIS"`), e o número ia para CNH sem motivo real.
- **Pouca ocorrência.** CNH raramente aparece nos documentos tratados.

### 2. Risco aceito

Documentos com CNH deixam de ser detectados automaticamente: **a tarja do
número da CNH depende do revisor, com a tarja manual.** Medido com números
gerados pelo próprio algoritmo do DV:

| O número da CNH | Antes | Agora |
|---|---|---|
| Só fecha o DV de CNH (~81%) | CNH, tarja inteira | nada |
| Fecha também o de PIS (~10%) | CNH, tarja inteira | PIS, tarja inteira |
| Fecha também o de CPF (~9%) | CNH, tarja inteira | CPF, **tarja parcial** (6 dígitos visíveis) |

Isso vale com ou sem o rótulo "CNH" ou "Carteira Nacional de Habilitação"
ao lado, porque esse rótulo não é mais âncora de nada. Os dois últimos casos
foram aceitos como estão, por decisão do DPO: nenhuma regra nova (como
transformar o rótulo de CNH em âncora negativa) foi criada. O caso do CPF é
o mais sensível, porque os 6 dígitos do meio dessa CNH ficam legíveis. O
golden set (`doc_teste_1_dados_diversos`) passou a esperar PIS no número
`02650306461`, que está rotulado como CNH no texto e fecha o DV de PIS.

Os testes de regressão estão em `tests/test_detectors_documentos.py`
(seção "Fase 10"). Eles geram CNHs válidas com o algoritmo do DV, só para
provar a premissa de cada caso.

### 3. Correção junto: escrita atômica com leitor concorrente no Windows

Achado ao rodar a suíte desta fase, sem relação com CNH. O processo filho de
cada job grava `estado.json` por `os.replace` sobre o arquivo existente. No
Windows, essa troca falha com `PermissionError` (`WinError 5`) se outro
processo estiver com o arquivo aberto naquele instante, e o servidor lê
`estado.json` a cada consulta de estado. Quando as duas coisas coincidiam,
o filho morria com código 1 e o job virava `ERRO` ("o processamento
terminou inesperadamente"), ao acaso. O teste do executor real falhava cerca
de 1 vez em 5.

**Correção:** `Armazenamento._gravar` tenta o `os.replace` até 5 vezes, com
0,1 s entre as tentativas, a mesma janela da remoção (Fase 3, item 11).
Esgotadas as tentativas, o erro sobe, o arquivo antigo fica intacto e o
temporário é apagado. Dois testes em `tests/test_api.py` seguram o arquivo
aberto e falhavam antes da correção; o teste do executor real passou 10 de
10 vezes depois dela.

## Fase 11 — Nenhum documento sobrevive ao servidor

Desligar o servidor descarta todos os documentos em revisão, vencidos ou
não, exportados ou não. O que uma queda forçada deixar no disco é apagado
na subida seguinte, também vencido ou não. O resto das fases anteriores
fica como está: política de redação, login, log, TTL, `DELETE`, exportação
e a varredura periódica.

### 1. Por quê

A limpeza só rodava com o servidor ligado: remoção na leitura, purga de
vencidos na subida e a cada `REDATOR_PURGA_SEGUNDOS`. Um servidor desligado
com jobs em revisão deixava o `original.pdf` e o `resultado.json` (com os
valores detectados) no disco. No teste real desta fase, depois de um
`taskkill /F`, a subida seguinte **manteve** o job, porque ele ainda estava
dentro do TTL de 30 minutos. Ele só sairia na primeira varredura depois do
TTL.

### 2. Desligamento limpo (Ctrl+C)

No `finally` do lifespan (`app.criar_app._ciclo`), nesta ordem:

1. para o varredor periódico;
2. `executor.encerrar()`: `terminate`, `kill` se preciso, e espera. Não
   mudou;
3. `_descartar_todos(config, "desligamento")`, que chama
   `Armazenamento.remover_todos()` com a mesma retentativa de `rmtree`
   (Fase 3, item 11). Roda depois do executor para nenhum filho estar
   escrevendo no diretório que some;
4. a trava de instância. No `redator-serve` a trava é do servidor e sai
   depois que `uvicorn.run` volta, ou seja, depois do lifespan. Quando a
   aplicação adquire a própria trava, ela sai no último `finally`.

Os passos 3 e 4 rodam mesmo se o `encerrar` levantar. Um job que não sai do
disco vira `CRITICAL` (`desligamento: falha ao apagar job <8 caracteres> do
disco; dado pessoal ficou retido`), e o desligamento continua. A linha vai
**sem traceback**, porque o traceback traria o caminho com o `job_id`
inteiro. O filtro `MascaraJobId` (Fase 8, item 5) o encurtaria de qualquer
forma, mas esta linha não depende dele.

### 3. A subida apaga o que sobrou (queda forçada)

A purga de vencidos na subida deu lugar a `_descartar_todos(config,
"subida")`. Todo job que está no disco na subida vem de uma vida anterior
do servidor: a trava garante que não há outra instância usando a pasta, e a
fila em memória já morreu. Isso revoga a Fase 8, item 6, quanto à subida.

- **Consequência aceita:** um documento em revisão não sobrevive a uma
  queda. Quem revisava reenvia o documento.
- `recuperar_interrompidos` continua rodando logo depois, mas só alcança o
  que não pôde ser apagado: esse job aparece como `ERRO` em vez de ficar
  `RECEBIDO` para sempre. A falha também vira `CRITICAL` (`subida: ...`), e
  o servidor sobe mesmo assim.
- A varredura periódica (`purgar_expirados`) e a remoção na leitura não
  mudaram.

### 4. Testes

Em `tests/test_servidor.py`, seção "subida e desligamento":

- um desligamento com jobs em `RECEBIDO`, `PROCESSANDO` (com um processo
  filho real travado, `_alvos_processo.travar_processando`) e `PRONTO`.
  Depois dele não há job na pasta, o pid do filho está morto e não há filho
  ativo;
- um job preso (arquivo mantido aberto, só no Windows), no desligamento e na
  subida. Há `CRITICAL` só com os 8 caracteres, sem traceback, e o
  desligamento ou a subida vai até o fim;
- a trava liberada por último, no caminho em que a aplicação tem a própria
  trava (processador e trava espiões) e no `redator-serve`;
- a subida apaga um job vencido e um não vencido.

Os dois testes da Fase 8 que fixavam o comportamento antigo ("subida
preserva válidos" e "subida marca interrompidos como erro") foram
substituídos. `recuperar_interrompidos` ganhou um teste direto.

Teste por sabotagem: sem o descarte no desligamento, os 4 testes de
desligamento e o do job preso na subida quebram (este último porque o job,
solto, ainda deveria sair no desligamento). Sem o descarte na subida,
quebram os 2 testes de subida.

Teste real, com PDF fictício e `uv run redator-serve` em loopback:

- **Ctrl+C de verdade.** O servidor rodou num console próprio, e o Ctrl+C
  foi enviado por `AttachConsole` + `GenerateConsoleCtrlEvent`. O job
  `PRONTO` não exportado foi descartado, nenhum processo da árvore sobrou e
  a porta 8731 ficou livre;
- **`taskkill /F /T`.** O job ficou no disco, como esperado. A subida
  seguinte o apagou antes de atender a primeira requisição.

### 5. Limitações

- **Queda forçada sem nova subida.** O dado fica no disco até o servidor
  voltar. Nada dentro do processo cobre esse caso: seria preciso uma tarefa
  agendada fora dele.
- O `.instancia.lock` continua na pasta de jobs depois do desligamento. É
  um arquivo vazio, sem dado de documento.
- No Windows, o Ctrl+C chega também aos processos filhos, que estão no
  mesmo console. Um filho que morre por conta própria antes do `encerrar`
  é apagado do mesmo jeito.

## Fase 12 — Troca de tipo pelo revisor (CPF × PIS)

No piloto, um CPF foi classificado como PIS e saiu com tarja inteira, em vez
de `***.456.789-**`. Agora quem revisa pode corrigir o tipo de uma entidade
detectada, e a tarja passa a seguir a política do tipo escolhido. A política
de cada tipo não mudou. Junto entraram: uma sinalização para revisão quando
a escolha entre CPF e PIS é frágil, duas regras novas na verificação e a
correção de um achado antigo da interface (o redimensionamento de tarjas da
API, item 6).

### 1. Como o detector escolhe entre CPF e PIS

CPF e PIS são os únicos tipos de 11 dígitos com DV. Os dois detectores usam
a mesma regex tolerante, então **a máscara não os diferencia**: escrito como
`657.95630.87-0`, o número continua disputado pelos dois.

- **Fecha os dois DVs:** decide o rótulo mais à direita entre os de CPF e os
  de PIS (PIS, PASEP, NIT…), na linha do número até ele (40 caracteres), ou
  na linha de cima quando o número abre a linha. Sem rótulo, os dois
  detectores emitem com confiança 0,6 e o desempate final é o nome do tipo
  (`"CPF" < "PIS"`): o CPF vence por ordem alfabética.
- **Fecha só um DV:** sai esse tipo, e o rótulo do outro é ignorado.

Daí as três formas de um CPF virar PIS: o número não fecha o DV de CPF
(digitado errado na origem) e fecha o de PIS por acaso, cerca de 1 em 11;
um rótulo combinado como `CPF/PIS:`; ou um cabeçalho de tabela na linha de
cima, como `Nome CPF PIS`. A tabela completa, medida com números fictícios,
está nos testes da seção "Fase 12" de `tests/test_detectors_documentos.py`.

### 2. A troca de tipo

`redator.troca.tipos_permitidos` é o ponto único da regra:

- só entre `TIPOS_TROCAVEIS` (CPF, PIS, RG, CNS, título de eleitor), e só
  para um tipo cuja ação no perfil é `TARJAR`. Para "não é dado pessoal" já
  existe a rejeição;
- `CPF_MASCARADO` fica de fora dos dois lados. Como origem, não tem os 11
  dígitos; como destino, a redação nunca o tarja, e a troca viraria um jeito
  de publicar;
- **o destino que tem DV precisa fechá-lo.** A troca para CPF é a única que
  diminui a tarja, e só existe para um número que é CPF válido. O CPF
  digitado errado que fecha só o DV de PIS continua PIS, com tarja inteira.
  RG, sem DV, é aceito como destino: a tarja dele é inteira.

Contrato, compatível com o `dist` anterior, que não conhece os campos novos:

- `EntidadeResponse.tipos_alternativos`: as trocas permitidas, cada uma com
  a tarja calculada pela mesma `bboxes_for_entity` da exportação. A prévia
  de uma troca não tem como divergir do PDF final. O campo tem padrão vazio,
  e um `resultado.json` antigo continua válido;
- `DecisaoEntidade.tipo`: opcional. Ausente, ou igual ao detectado, não troca
  nada.

Na exportação, `_montar_redacao` **recalcula** `tipos_permitidos` sobre a
entidade reprocessada, sem confiar no que a interface recebeu. Recusa com
400, sem o valor na mensagem: troca com `PUBLICAR`, tipo desconhecido, tipo
fora da lista e `tipo` numa tarja manual. A conferência de reprocessamento
(`_entidades_conhecidas`) continua comparando com o tipo ORIGINAL; a troca é
aplicada depois dela, e a entidade corrigida é a que vai para a redação e
para a verificação.

O log registra uma linha por exportação com troca, só com os pares e as
contagens (`exportacao do job 1a2b3c4d: tipo(s) corrigido(s) pelo revisor:
PIS->CPF x1`). O `job_id` vai com 8 caracteres já na chamada, sem depender
do filtro. Não entram o valor nem o id da entidade.

### 3. Verificação: duas regras novas, ambas mais rígidas

A verificação continua sem importar `redacao` nem `troca`. Ela recebe as
entidades esperadas já com o tipo corrigido e confere por conta própria.

1. **Correspondência só pelo texto normalizado, sem o tipo.** A re-detecção
   acha um valor vazado com o tipo que o detector dá, não com o corrigido.
   Exemplo: um CPF trocado para PIS que voltasse ao resultado seria achado
   como (CPF, valor), não casaria com o esperado (PIS, valor), e a
   verificação aprovava. Sem o tipo, a chave acusa tudo o que a anterior
   acusava, e mais.
2. **O meio de 11 dígitos só é legítimo para CPF.** Um esperado `TARJAR` de
   11 dígitos de outro tipo sai com tarja inteira. Se o trecho do meio dele
   (`.956.308-`) aparecer no resultado, é a geometria do CPF aplicada onde
   não devia, e reprova (`_meios_de_tarja_inteira`).

Cada regra tem um teste de sabotagem que só passa com ela: escritos antes da
implementação, falharam; com a regra desligada depois, voltam a falhar.
**Consequência aceita da regra 2:** o mesmo número sob "CPF" numa linha e
"PIS" noutra sai como CPF parcial e PIS inteiro, e a conferência não sabe
de qual dos dois é o meio que sobrou. Ela reprova; quem revisa resolve
deixando os dois com o mesmo tipo.

### 4. Escolha frágil entre CPF e PIS pede revisão

O detector liga `requires_review=True`, sem mudar tipo, confiança,
geometria nem verificação, em três casos:

- o número fecha os dois DVs e nenhum rótulo decide;
- fecha os dois e há rótulo dos DOIS na janela (`CPF/PIS:`, ou o cabeçalho
  de tabela na linha de cima);
- fecha só um DV, e o rótulo na janela é do outro tipo (`CPF nº` diante de
  um número que só fecha o DV de PIS).

A tarja fica âmbar e trava a confirmação até ser aberta, e é aí que quem
revisa corrige o tipo, se for o caso. O custo é mais pendências em
documentos com tabelas de CPF e PIS.

### 5. Interface

- **Seletor de tipo** na barra de ações da tarja selecionada, só quando o
  servidor ofereceu alternativas e a tarja está ativa. A troca usa a tarja
  que veio em `tipos_alternativos`; voltar ao tipo detectado restaura a
  original.
- **Aparência própria**, `corrigida` (verde), com legenda, `PIS → CPF` na
  lista lateral, uma linha no tooltip e a contagem no resumo final.
- Trocar conta como **revisado**, como rejeitar.
- O `tipo` só vai na decisão de uma tarja ativa: numa rejeitada a troca não
  tem efeito, e o servidor recusa troca com `PUBLICAR`.

### 6. Achado corrigido: redimensionar tarja da API não tinha efeito

A interface mostrava alças de redimensionar em toda tarja selecionada, mas
só as caixas de uma tarja MANUAL vão para o servidor (`montarDecisoes`), e o
servidor ignora `bboxes` de uma entidade que ele já conhece. Quem aumentasse
uma tarja da API para cobrir mais texto via na tela uma tarja maior do que a
que saía no PDF: tarja a menos, em silêncio. Agora as alças só aparecem em
tarja manual, e o reducer ignora ajuste em tarja da API. Para cobrir mais
texto, desenha-se uma tarja manual. O contrato do servidor não mudou.

### 7. Riscos aceitos

- **Quem revisa troca um PIS verdadeiro para CPF.** Cerca de 1 em 11 números
  de PIS também fecham o DV de CPF, e para eles a troca é oferecida. Feita
  por engano, deixa 6 dígitos do PIS visíveis. A regra de DV reduz o risco,
  não o elimina. É decisão humana, e fica no log (sem o valor).
- **CPF digitado errado na origem** (fecha só o DV de PIS): a troca para CPF
  não aparece, e a tarja fica inteira. Tarja a mais, nunca vazamento.
- **Frontend sem compilação nesta máquina.** Os fontes foram editados sem
  `tsc` nem build (não há Node aqui). Erros de tipo só aparecem quando o
  `dist` for gerado. O `dist` atual continua funcionando com o backend novo,
  mas ainda tem as alças nas tarjas da API e não tem o seletor, até ser
  regerado.

### 8. Testes

- `tests/test_troca.py`: a tabela de `tipos_permitidos`; a compatibilidade
  com o `resultado.json` antigo; as alternativas iguais a
  `bboxes_for_entity`, em PDF nativo (5 caixas para CPF) e em OCR (span
  inteiro); a exportação PIS→CPF (sobra `.956.308-`) e CPF→PIS (nenhum
  dígito); os 400 e o job que continua vivo depois deles; o log.
- `tests/test_verificacao.py`, seção "tipo corrigido": as duas sabotagens,
  a tarja inteira e a parcial aprovadas, e o mesmo número como CPF e PIS.
- `tests/test_detectors_documentos.py`, seção "Fase 12": a tabela de
  diagnóstico, com tipo e confiança iguais aos medidos antes da fase.
- O frontend não tem estrutura de testes. Verificação manual necessária
  depois do build:
  1. Selecionar uma tarja da API: não aparecem alças nos cantos.
  2. Selecionar uma tarja manual: as alças aparecem e redimensionam.
  3. Num documento com `PIS: 657.956.308-70`, selecionar a tarja: o seletor
     oferece "PIS (detectado)", CPF e RG.
  4. Escolher CPF: a tarja vira 5 caixas verdes; a lista mostra
     `PIS → CPF`; o resumo final lista a troca.
  5. Voltar para "PIS (detectado)": a tarja inteira volta.
  6. Rejeitar uma tarja trocada e exportar: sai sem tarja e sem erro.
  7. Exportar com a troca: o PDF sai com `PIS: .956.308-`.

## Fase 13 — Retorno do piloto: CNPJ, seleção em grupo e CPF não detectado

Um colega testou o piloto e apontou três coisas: quer marcar em grupo o que
tarjar (por exemplo, nenhum CEP); quer "tirar o CNPJ"; e um CPF que estava
como texto selecionável no PDF não foi detectado. O diagnóstico usou só PDFs
fictícios.

### 1. CNPJ e processo saíam tarjados pela tela

O perfil manda publicar CNPJ e número de processo, mas a interface nunca
soube disso. A API não enviava a ação do perfil, e toda entidade nascia
como tarja ativa e ia para a exportação como `TARJAR`
(`montarDecisoes`). Pela tela, o CNPJ e o processo saíam tarjados, a menos
que alguém os rejeitasse um a um. Era tarja a mais, nunca vazamento.

- **Servidor:** `EntidadeResponse.acao_sugerida`, calculada por
  `perfil.decidir_acao`. É só sugestão; quem decide continua sendo a
  decisão enviada na exportação, e o contrato da exportação não mudou. O
  padrão `TARJAR` mantém válido o `resultado.json` antigo.
- **Interface:** a entidade com `PUBLICAR` sugerido nasce "não tarjar"
  (caixa tracejada) e fica num grupo recolhido "Publicados pelo perfil",
  separado da lista. Ela não some: o CNPJ de um MEI identifica uma pessoa, e
  quem revisa pode tarjá-lo.
- **Compatibilidade:** o `dist` anterior ignora o campo e continua mandando
  `TARJAR` em tudo. Funciona, com o comportamento antigo, até ser regerado.

Remover o detector de CNPJ foi medido e descartado. CNPJ com pontuação não é
tomado por nenhum outro tipo; ele só deixaria de ser mostrado. O CNPJ só
com dígitos e sem rótulo que passa no Luhn (cerca de 1 em 10) já sai como
`CARTAO_CREDITO`: no empate sem rótulo, `CARTAO_CREDITO` vem antes de
`CNPJ` em ordem alfabética. Esse desempate **fica como está**, por decisão:
o erro é para o lado seguro, tarja a mais.

### 2. Seleção em grupo

Na seção "Por tipo" do painel, cada tipo mostra quantas estão tarjadas e
tem dois botões, **Tarjar todos** e **Não tarjar todos**.

- O grupo é pelo tipo atual: um PIS trocado para CPF conta como CPF, e a
  troca fica. Tarja manual e `CPF_MASCARADO` (que a redação nunca tarja)
  ficam de fora.
- "Não tarjar todos" passa por um modal de confirmação. Ele diz quantos
  valores ficarão legíveis e quantos deles estão sinalizados para revisão e
  nunca foram abertos.
- A ação em grupo **não** marca os itens como vistos. Os sinalizados que
  continuarem tarjados continuam pendentes.
- O modal final ganhou uma tabela por tipo: tarjadas e não tarjadas, com
  destaque para o tipo que terá algum valor legível.

### 3. Caracteres que o PDF devolve no lugar do digitado

Com fonte TrueType embutida, um glifo pode servir a mais de um código, e a
extração escolhe um deles. Medido com PDFs fictícios: o `-` digitado volta
como U+00AD (hífen suave) em Arial e Times, como U+2010 em Calibri e Segoe
UI, e como U+2011 em Cambria. O `)` volta como U+FD3F em Segoe UI. U+2010 e
U+2011 já eram normalizados; o U+00AD não era, e **um CPF perfeito e
visível não era detectado**. Pelo mesmo motivo, um telefone com `)` trocado
também não era.

`normalize.py` passou a trocar, sempre um caractere por um (os offsets não
mudam):

- U+00AD e U+2212 (sinal de menos) por `-`;
- U+FD3E por `(` e U+FD3F por `)`.

**Não foi feito, por decisão, e continua sem detecção:** caracteres de
largura zero entre os dígitos (U+200B, U+200C, U+200D, U+2060, U+FEFF),
número quebrado em duas linhas ou em duas células, e número colado ao rótulo
sem separador (`CPF52998224725`).

### 4. Rótulo colado ao número por separador

`CPF-529.982.247-25` e `Fulano - CPF-529.982.247-25 - Rua X` não eram
detectados. O motivo é a segunda regra de `_fronteiras.ANTES`: ela recusa
número precedido de letra + separador, para barrar código como
`A-52998224725`, e por isso recusava também o `F-` de `CPF-`. A correção
vale só para o rótulo de CPF (`detectors/_rotulo_cpf.COLADO_AO_ROTULO`): o
detector de CPF aceita o número colado por `-`, `.` ou `/` quando o que vem
antes é `CPF`, `CPF/MF` ou `C.P.F.`. `A-…` e `RG-…` continuam barrados.
`CPF - `, `CPF:` e `CPF/MF ` já funcionavam.

### 5. CPF com rótulo e DV inválido

Um CPF digitado errado no documento, ou lido errado pelo OCR, não fecha o
DV e ficava visível. `contextual.DetectorCpfDvInvalido` o devolve como CPF,
com `validated=False`, `requires_review=True` e confiança 0,7. Condições:

- 11 dígitos que não fecham o DV de CPF nem o de PIS. O que fecha o de PIS
  continua PIS, como na Fase 12;
- dígitos não todos iguais (`000.000.000-00` é marcador) e nenhuma âncora
  negativa;
- **o rótulo governa o número** (`_rotulo_cpf.rotulo_que_governa`): entre
  os dois só conectivos — espaço, `:`, `-`, `–`, `/MF`, `nº`, `n°`, `no`,
  `sob o`, `do titular` — e no máximo uma quebra de linha.

A regra "estreita" foi escolhida porque a outra opção, aceitar qualquer
rótulo de CPF a até 40 caracteres, deu falso positivo em textos fictícios:
uma matrícula ou um NIS logo depois de um CPF na mesma linha. Com a regra
estreita esses casos não disparam. No golden set ela não acrescenta nada
(não há ali CPF rotulado com DV inválido).

**A tarja é inteira.** O número pode não ser um CPF, e a tarja parcial
deixaria 6 dígitos de outra coisa à mostra. `bboxes_for_entity` passou a
dar a tarja parcial só para CPF cujo DV fecha. Isso vale para a prévia e
para a exportação, e também para um CPF montado à mão ou vindo da troca.
A troca de tipo de um CPF desses só oferece RG.

**Verificação:** `_meios_de_tarja_inteira` (Fase 12, regra 2) aceitava o
meio de qualquer CPF. Agora aceita só o de CPF cujo DV fecha, conferido ali
mesmo com `validators`, sem importar a redação. Teste de sabotagem nos dois
sentidos:

- a redação voltando a tarjar parcial um CPF inválido é reprovada, e o
  teste falhava antes do ajuste;
- desligado o critério de DV em `bboxes_for_entity`, caem os três testes
  de tarja inteira, inclusive pela própria verificação.

### 6. Proposta registrada, não implementada: valores institucionais

Uma lista configurável de valores institucionais (o CEP, o e-mail e o
telefone da própria fundação) tratados como `PUBLICAR`:

- **Onde ficaria:** um arquivo fora do repositório, por exemplo
  `%LOCALAPPDATA%\redator\institucionais.txt`, apontado por variável de
  ambiente e passado no `Config` (que vai ao processo filho). Seria um valor
  por linha, com o tipo, comparado sem pontuação e sem caixa. A regra
  entraria em `perfil.decidir_acao`, como a docstring do módulo já prevê, e
  chegaria à tela por `acao_sugerida`.
- **Custo:** baixo, agora que `acao_sugerida` existe: um módulo pequeno, a
  configuração e os testes.
- **Risco:** uma entrada errada, como o celular pessoal de um servidor
  cadastrado como institucional, **publica esse dado em todo documento**, e
  a verificação pós-redação não protege valores `PUBLICAR`. Por isso exige
  governança:
  - a lista é aprovada pelo DPO e versionada;
  - a subida registra no log só a contagem de valores;
  - mudar a lista exige reiniciar o servidor.

  O revisor continuaria vendo esses valores e podendo tarjá-los.

### 7. Ferramenta de diagnóstico

`tools/diagnosticar_pdf.py` (fora de `src/`) roda nos documentos reais, na
máquina de quem os tem. Para cada trecho que parece CPF ela imprime só
posição, quantidade de dígitos, a forma com `#` no lugar de cada dígito, o
código Unicode de cada separador, se os DVs de CPF e de PIS fecham, e o que
o sistema detectou ali. Ela nunca imprime dígito, texto ao redor nem nome
de arquivo. Foi testada só com PDFs fictícios, conferindo que nenhum dígito
dos documentos aparece na saída.

### 8. Riscos e limitações

- **Frontend sem compilação nesta máquina.** Os fontes foram editados sem
  `tsc` nem build. O `dist` atual continua funcionando com o backend novo,
  mas segue tarjando CNPJ e processo por padrão e não tem a seleção em
  grupo, até ser regerado.
- **"Não tarjar todos" é uma decisão em massa.** O modal avisa quantos
  valores ficam legíveis e quantos nunca foram abertos, mas não obriga a
  abrir cada um.
- **Testes em PDF dependem das fontes do sistema.** Os de
  `tests/test_caracteres_de_pdf.py` conferem primeiro que a fonte reproduz
  o caractere, e são pulados onde ela não reproduz.

### 9. Testes

- `tests/test_caracteres_de_pdf.py`: cada troca um por um com o mapa
  intacto; CPF com U+00AD e U+2212 e telefone com U+FD3E e U+FD3F, no texto
  direto e em PDF fictício; o CPF com hífen U+00AD sai com 5 caixas.
- `tests/test_cpf_dv_invalido.py`:
  - o rótulo colado (`CPF-`, `CPF/MF-`, `C.P.F.-`, `Fulano - CPF-… - Rua X`)
    e o código colado que continua barrado;
  - os conectivos aceitos com DV inválido e os falsos positivos que não
    disparam;
  - a tarja parcial só com DV válido;
  - a exportação pela API e a sabotagem da verificação.
- `tests/test_exportar.py`, seção `acao_sugerida`: a sugestão do perfil, a
  exportação por ela (CNPJ e processo legíveis), a decisão da interface
  anterior ainda aceita, e o `resultado.json` antigo.
- O frontend não tem estrutura de testes. Verificação manual necessária
  depois do build:
  1. Abrir um documento com CNPJ: a caixa vem tracejada, fora da lista, no
     grupo "Publicados pelo perfil".
  2. Restaurar um CNPJ: ele passa a ser tarjado.
  3. "Não tarjar todos" num tipo com tarjas ativas: abre a confirmação com
     a contagem; "Cancelar" não muda nada.
  4. Confirmar: as caixas ficam tracejadas e a contagem do tipo cai a zero.
  5. "Tarjar todos": volta sem confirmação.
  6. No modal final, a tabela por tipo bate com o painel.

## Fase 14 — PIS só com rótulo

O PIS passa a ser detectado **apenas** quando um rótulo de PIS governa o
número. Decisão do DPO, opção A das duas apresentadas (a opção B, remover o
PIS por completo, não foi adotada). O tipo `PIS`, a política (tarja
inteira) e a troca de tipo CPF↔PIS (Fase 12) continuam. Frontend e `dist`
não mudam.

### 1. Por quê: falsos positivos

O DV de PIS fecha para cerca de 1 em cada 11 números de 11 dígitos
quaisquer. Sem exigir rótulo, matrícula, código ou qualquer número de 11
dígitos que fechasse o DV virava PIS e saía tarjado. Medição antes da
mudança, só em contagens: no golden set, 5 PIS detectados, 3 com âncora e
2 sem; nos PDFs fictícios do projeto, 8 PIS, 3 com âncora e 5 sem.

### 2. A regra

O mecanismo é o mesmo "rótulo que governa" do CPF (Fase 13). O módulo
`detectors/_rotulo_cpf.py` passou a se chamar `detectors/_rotulo.py`, e a
lista de conectivos é a mesma.

- **Rótulos de PIS:** PIS, PASEP, PIS/PASEP, PIS/PASEP/NIT, NIT e NIS. NIS
  entrou também nas âncoras de PIS (`anchors.py`), para que o rótulo decida
  quando o número fecha os dois DVs.
- **Com rótulo e DV de PIS válido:** PIS, como antes, com tarja inteira. Se
  o número fecha também o DV de CPF, o rótulo decide: PIS.
- **Com rótulo e DV inválido:** PIS não validado (`validated=False`), para
  revisão, confiança 0,7, tarja inteira. É o mesmo detector do CPF não
  validado, agora genérico (`contextual.DetectorDvInvalidoRotulado`).
- **Sem rótulo:** nenhum PIS. O número que fecha o DV de CPF continua CPF,
  com a mesma confiança e a mesma revisão de antes (Fase 12). Os demais não
  geram entidade.
- **Número colado ao rótulo** (`PIS-747...`): aceito, como o do CPF.
- **Fecha só o DV de PIS, sob rótulo de CPF** (`CPF nº 747.639.674-36`):
  antes saía PIS (Fase 12). Agora não há rótulo de PIS governando, e o
  número segue a regra do CPF não validado: CPF, para revisão, tarja
  inteira. A troca de tipo oferece PIS e RG.

O exemplo `PIS: 123.456.789-00` do pedido fecha o DV de PIS. Por isso sai
PIS validado, e não PIS não validado. O caso de DV inválido foi testado com
`123.456.789-01`, que não fecha nenhum dos dois.

Depois da mudança: no golden set, 2 PIS detectados (os 2 com rótulo que
governa); nos PDFs fictícios, 3 (os 3 com rótulo).

### 3. Risco aceito

**PIS sem rótulo não é detectado** e depende de tarja manual na revisão.
Isso inclui:

- o PIS cujo rótulo não o governa, como "PIS" seguido de palavras e o
  número na linha de baixo;
- o rótulo a mais de 40 caracteres;
- o número de CNH que fecha o DV de PIS. Na Fase 10 ele saía PIS, com tarja
  inteira; agora, como os outros ~81% das CNHs, não gera entidade.

No golden set, 3 PIS anotados ficam sem detecção (`doc_teste_1_dados_diversos`).
O gabarito não foi alterado: ele descreve o que o documento contém. Os três
entraram em `FALSOS_NEGATIVOS_ACEITOS` (`tests/test_golden_set.py`), com um
teste que acusa se algum voltar a ser detectado.

Um PIS sem rótulo que fecha também o DV de CPF (cerca de 1 em 11) continua
saindo como CPF, com tarja parcial e sinalizado para revisão (Fase 12). Não
houve mudança aqui.

### 4. Verificação

Não mudou e continua independente. Um PIS esperado que volta ao resultado
sem o rótulo, e que por isso a re-detecção não emite mais, ainda reprova,
pela conferência do meio de 11 dígitos (Fase 12, regra 2). Há um teste
para isso.

### 5. Testes

- `tests/test_pis_rotulo.py`: os rótulos de PIS com DV válido; o DV
  inválido com rótulo; os falsos positivos sem rótulo; o CPF sem rótulo;
  `CPF nº` diante de um número que só fecha o DV de PIS; a tarja inteira; a
  exportação e a verificação; a API.
- Os testes que fixavam o PIS sem rótulo foram atualizados, cada um
  registrando a mudança:
  - a tabela da Fase 12;
  - o número de CNH que fecha o DV de PIS (Fase 10);
  - `test_pis_dos_fixtures_nao_colide`;
  - o caso de troca recusada em `test_troca.py`;
  - o CPF da Fase 13 que fecha o DV de PIS.
- O PIS saiu dos casos genéricos `CASOS_VALIDOS`, que testam o número sem
  rótulo.
- **Sabotagem:** sem a exigência de rótulo, quebram 15 testes, entre eles
  todos os de falso positivo e o do falso negativo aceito do golden set.

### 6. Acréscimo: o rótulo "ao lado", para o PIS de DV válido

A regra do item 2 perdeu um PIS com rótulo no golden set. Era "PIS"
seguido de palavras, com o número na linha de baixo: um cabeçalho de
tabela. Para recuperá-lo, o PIS **de DV válido** passou a sair também quando
o rótulo de PIS está na janela de âncora antiga (40 caracteres antes, na
linha, ou a linha de cima quando o número abre a linha), com duas travas
(`documentos._rotulo_aceito`):

1. **Nenhum dígito entre o rótulo e o número** (`_rotulo.rotulo_ao_lado`).
   Com outro número no meio, o rótulo é desse outro: em
   `PIS: 120…, matrícula 747…` só o primeiro é PIS.
2. **Âncora negativa depois do rótulo suprime.** Em
   `Inscrição no PIS/PASEP e protocolo 747…` e
   `NIS do responsável; Código 747…`, nada sai.

O PIS de DV inválido continua exigindo o rótulo que governa (item 2).

Antes de implementar, a camada sem as travas foi medida e reintroduzia 4
falsos positivos em textos fictícios. Com as travas, e na mesma medição:

| Conjunto | Recupera | Acrescenta sem relação com PIS |
|---|---|---|
| Golden set | 1 PIS anotado | 0 |
| PDFs fictícios | 0 | 0 |
| Textos de risco | 2 verdadeiros (`PIS do servidor João: …`; cabeçalho `PIS  Matrícula` com o PIS na 1ª coluna) | 1, aceito (abaixo) |

**Falsos positivos conhecidos e aceitos**, por decisão (erram para o lado
seguro: tarja a mais):

- `Programa PIS - matrícula 747…`: "matrícula" não é âncora negativa, e
  não foi criada lista de bloqueio;
- o cabeçalho `Matrícula   PIS` com o número da 1ª coluna abrindo a linha
  de baixo: a matrícula sai PIS. Isso já acontecia no item 2, porque o
  rótulo da linha de cima "governa" através de uma quebra de linha. É o
  preço de manter `Nome CPF PIS`, e não foi alterado.

**Defeito corrigido junto.** Na primeira versão do item 2, um número que
fecha os dois DVs, com rótulo de PIS na janela que não é aceito, **saía sem
entidade nenhuma**: o CPF cedia ao rótulo de PIS no desempate, e o PIS não
era emitido. Exemplos: `PIS: 120…, matrícula 657.956.308-70` e
`PIS (2 vias): 657.956.308-70`. Isso contrariava a regra "sem rótulo, o
número que fecha o DV de CPF continua CPF". Agora o CPF só cede a um rival
que de fato sai (`documentos._emitido`). Quando não cede, sai como CPF com
confiança 0,6 e para revisão. Com âncora negativa e sem rótulo de CPF, o
número continua suprimido, como qualquer CPF sem rótulo.

O golden set saiu de 2 para 3 PIS detectados. `FALSOS_NEGATIVOS_ACEITOS`
perdeu o PIS recuperado; ficam os dois sem rótulo nenhum.

**Achado relatado, não alterado: âncora negativa no CPF rotulado.** O
detector de documentos só consulta a âncora negativa quando NÃO acha rótulo
do próprio tipo na janela. Para o CPF validado isso gera falso positivo do
lado seguro: em `CPF 657.956.308-70, protocolo 123.456.789-09`, o protocolo
que fecha o DV de CPF sai CPF (0,99, tarja parcial). Nos exemplos
fictícios não houve supressão indevida:

- `Protocolo do CPF: 529…` e `CPF: 529… (protocolo)` saem CPF;
- `Protocolo 529…`, sem rótulo, é suprimido, como sempre foi.

O CPF não validado não tem o problema: o rótulo que governa não deixa
palavra nenhuma entre o rótulo e o número.

## Fase 15 — Prévia do CPF parcial: uma caixa sobre o campo

A prévia do CPF validado em PDF nativo mostrava 5 caixas soltas, uma por
dígito oculto. Para clicar, aceitar ou rejeitar, o revisor precisava acertar
uma delas. Agora a tela mostra **uma caixa sobre o campo inteiro do CPF**,
que é onde se clica, e o preenchimento continua só nas pontas. A política da
Fase 9 não muda: o PDF final sai `***.456.789-**`.

### 1. O campo só serve à interface; a tarja continua sendo `bboxes`

- `EntidadeResponse` e `TipoAlternativo` ganharam `bbox_campo`
  (padrão `[]`). É `bboxes_for_span` sobre o span inteiro da entidade, uma
  caixa por linha, calculado em `jobs._converter` para **toda** entidade.
  A troca de tipo não muda o span, então cada alternativa leva o mesmo
  campo da entidade.
- `bboxes` continua sendo a geometria de **redação**, e `bboxes_for_entity`
  continua sendo o ponto único dela, para a prévia e para a exportação.
- O servidor **nunca** tarja por `bbox_campo`. A exportação não lê nada da
  geometria guardada no resultado: ela reprocessa o PDF e chama
  `bboxes_for_entity` (Fase 5, item 1). Exportação e verificação não
  mudaram.
- O campo e `bboxes` só diferem no CPF validado de origem nativa. Em OCR, no
  CPF não validado e em todos os outros tipos, os dois coincidem.

### 2. Interface

- A tarja guarda também o campo (`Tarja.campo`, e `campoOriginal` para
  desfazer a troca). A troca de tipo usa as `bboxes` e o `bbox_campo` da
  alternativa escolhida.
- Quando o campo vem preenchido e é diferente de `bboxes`
  (`tarjaParcial`), a overlay desenha:
  - o **contorno do campo inteiro**, que é a área de hover, clique, seleção,
    aceitar e rejeitar, com a cor da aparência e o tracejado de rejeitada;
  - o **preenchimento só nas caixas de `bboxes`**, as pontas, mais forte que
    o da tarja comum. O meio fica só com contorno, sem preenchimento: é o que
    continua visível no PDF final. As pontas não recebem evento.
- O tooltip ganha uma linha ("Tarja parcial: só as pontas preenchidas saem
  tarjadas; o meio, só contornado, fica visível no PDF final"). A legenda
  ganha uma amostra própria, mostrada só quando há alguma tarja parcial no
  documento.
- Sem `bbox_campo` (backend anterior) ou com o campo igual a `bboxes`, nada
  muda na tela. Tarjas manuais não mudam. Tarja da API continua sem alças.

### 3. Compatibilidade

O contrato é aditivo. O `dist` atual ignora o campo novo e continua
mostrando as 5 caixas. A mudança visual só aparece depois de um novo build
do frontend, que não foi feito nesta fase (só fontes). Um `resultado.json`
gravado antes do campo continua válido, com `bbox_campo` vazio.

### 4. Testes

`tests/test_bbox_campo.py`:

- o campo é `bboxes_for_span` do span inteiro para toda entidade, com o
  mesmo conjunto de linhas, inclusive num CPF partido em duas linhas
  (página sintética);
- CPF validado nativo: `bboxes` com 5 caixas, todas contidas no campo;
- CPF de OCR, CPF não validado, CNPJ e telefone: campo igual a `bboxes`;
- as alternativas têm o mesmo campo da entidade;
- `resultado.json` sem o campo continua válido;
- **a exportação não usa o campo:** três jobs do mesmo PDF, com o campo
  verdadeiro, vazio e adulterado para a página inteira, exportam PDFs com o
  mesmo texto extraído, com o meio do CPF presente;
- **sabotagem permanente:** com a redação trocada para a geometria do campo,
  o meio do CPF some do PDF exportado e a conferência do texto acusa. A
  verificação independente aprova mesmo assim, porque tarja a mais não vaza
  nada. Por isso a prova é o texto exportado.

Sabotagem real, feita uma vez e desfeita: com `redigir_pdf` tarjando pelo
span inteiro (a geometria do campo), quebram 15 testes, entre eles o novo de
exportação, `test_cpf_tarjado_nao_aparece_no_pdf_baixado` e os de
`test_redacao.py` que exigem o meio do CPF.

## Fase 16 — Falsos positivos: valores em reais e "Agência" de notícias

Dois falsos positivos do piloto: um relatório de investimentos (PDF nativo,
tabelas de valores em reais) e uma lista de referências. Só backend; o
`dist` não muda. Os testes usam fixtures sintéticas com a mesma estrutura.

### 1. Diagnóstico

**Valores em reais viravam CPF, mas não pela vírgula.** O separador do
padrão tolerante é `[.\-/ ]` (`_fronteiras.py`). A vírgula nunca foi
separador, e o normalizador não mexe nela. Um valor `XXX.XXX.XXX,XX`
sozinho não é detectado, mesmo quando os 11 dígitos fecham o DV de CPF
(testado em 2000 valores).

O que gerava o CPF era a **fileira de tabela**. A extração une as células
com espaço (Fase 2, item 3), e o candidato pegava o fim de um valor e o
começo do vizinho: em `905.904.148,41 284.933.415,19` saía
`41 284.933.415`, cujos 11 dígitos fecham o DV. As fronteiras `ANTES` e
`DEPOIS` só barram alfanumérico + `[.-/]`, então `,41` servia de início e
`415,19` de fim. Detector `cpf_dv`, sem âncora, fora do canônico: confiança
0,85, `validated=True`. O mesmo atravessamento, com um vizinho de 10
dígitos, gerava **título de eleitor** (`## #.###.###.###`).

**O ano virava agência/conta.** `agencia_conta_contextual` aceita 3 a 12
dígitos, e a âncora vale em qualquer ponto dos 40 caracteres da linha antes
do número, sem olhar o que há no meio. Em `Agência IBGE, 10 jul. 2025.` o
`2025` estava a 22 caracteres de "Agência". Confiança 0,99.

### 2. Regras

**Documentos com DV (todos os tipos):** candidato fora do formato canônico
encostado numa vírgula decimal — dígito + vírgula logo antes, ou vírgula +
dígito logo depois — é recusado (`documentos._colado_a_decimal`). O formato
canônico encostado na vírgula continua valendo: é a lista
`529.982.247-25,111.444.777-35`.

**CPF sem rótulo, fora do canônico, numa linha com valor em reais** (`R$` ou
`\d{1,3}(\.\d{3})+,\d{2}`) é recusado (`documentos._linha_monetaria`). Na
tabela, a linha é a fileira. O CPF canônico fica, porque numa folha de
pagamento o CPF divide a linha com o valor. Esta regra vale só para o CPF:
para cartão, ela recusaria um cartão real numa linha de cobrança.

**CPF com vírgula e rótulo** (`CPF 111.444.777,35`): sai CPF não validado,
para revisão, com tarja inteira mesmo que o DV feche. É o detector do CPF de
DV inválido com outro padrão (`contextual.detector_cpf_virgula`), e só vale
com o rótulo governando (`CPF`, `CPF/MF`, `C.P.F.`). Sem rótulo, não sai
nada. `bboxes_for_entity` não faz tarja parcial em CPF com vírgula, e a
verificação, por conta própria, passou a exigir tarja inteira dele
(`_meios_de_tarja_inteira`).

**Agência e conta** (`contextual._DetectorAgenciaConta`):

1. entre a âncora mais próxima e o número, nenhuma palavra. Podem ficar
   espaço, pontuação, dígitos e os marcadores `nº`, `n°`, `n.` e `número`.
   Dígito pode porque em `Agência/Conta: 1234 / 56789-0` a conta vem depois
   da agência;
2. um ano (4 dígitos de 1900 a 2100, sem DV) logo depois de mês, abreviação
   de mês ou "de" é descartado.

A trava 2 nunca age sozinha: o mês ou o "de" fica entre a âncora e o
número, e a trava 1 já descarta. Ela ficou como defesa a mais, por decisão,
com um teste que a exercita com a trava 1 desligada. A regra "Agência
seguida de nome de órgão" não foi implementada, porque a trava 1 basta.

**Descartado, por decisão:**

- exigir `-` antes dos 2 últimos dígitos do CPF. Não pegava o caso do
  piloto (`41 284.933.415` não tem separador ali) e derrubava as formas
  irregulares que a suíte fixa como CPF (`529 982 247 25`, `529.982.247.25`,
  `529-982-247.25`);
- descartar todo número de 1900 a 2100 como ano. Perderia `Agência: 2001`.

### 3. Limites conhecidos

O que a regra nova pode deixar de detectar:

- **CPF fora do canônico, sem rótulo, numa linha com valor em reais**
  (`Fulano 529 982 247 25 R$ 1.500,00`). Com hífen (`529.982.247-25`) ou com
  rótulo, continua.
- **CPF fora do canônico encostado em vírgula decimal**, como
  `529.982.247.25,00`. Não é forma real conhecida.
- **Agência ou conta com palavra entre a âncora e o número**:
  `Agência do Banco X: 1234`, `agência Centro 1234-5`,
  `conta bancária 12345-6` (o "bancária" não é âncora). Ficam para tarja
  manual.
- **Título de eleitor e CNS fora do canônico encostados em vírgula
  decimal**: mesma regra do CPF.

E o que continua passando: dois valores sem vírgula decimal lado a lado
(`905.904.148 284.933.415`) ainda podem fechar um DV. Não houve caso no
piloto.

### 4. Testes

`tests/test_valores_e_agencia.py`:

- os 5 valores do piloto, sozinhos e na mesma fileira;
- valores `XXX.XXX.XXX,XX` cujo DV de CPF fecha, gerados por loop, sozinhos
  e com `R$`;
- pares vizinhos cujo atravessamento fecha o DV de CPF e o de título,
  gerados por loop;
- uma tabela de investimentos em PDF, com colunas por coordenada:
  nenhuma entidade;
- `CPF: 111.444.777-35` continua CPF validado, com 5 caixas;
- CPF canônico em lista separada por vírgula, em folha de pagamento e com
  rótulo em linha monetária continua CPF;
- `CPF 111.444.777,35` com rótulo vai para revisão, com tarja inteira, e a
  verificação aprova. Sem rótulo, não sai nada;
- sabotagem: a tarja parcial no CPF com vírgula é reprovada;
- a referência do IBGE e outras agências de notícias: nenhuma
  AGENCIA_CONTA;
- `Agência: 1234-5 Conta: 12345-6`, `Ag. 1234 c/c 12345-6`, `nº`,
  `número`, `n.`, `Agência: 2001` e agência na linha de cima continuam;
- cada trava de agência sozinha barra a referência.

**Testes** (`tests/test_pis_rotulo.py`): os casos da medição, cada um com o
resultado medido — os recuperados, os bloqueados por cada trava, os que
continuam de fora, os dois falsos positivos aceitos — e o defeito do
desempate. Sabotagem:

- sem a trava 1, quebram os 3 testes dela;
- sem a trava 2, quebram os 3 dela;
- sem a correção do desempate, quebram os 2 dela.

## Fase 17 — Desempenho do job: OCR paralelo, progresso real e tempo limite

Achados A05, A07 e A16 da `AUDITORIA.md`. Muda só a extração do job;
detecção, perfil, redação, verificação e frontend ficam como estavam, e o
`dist` não muda. A saída é idêntica à de antes (item 5).

### 1. OCR paralelo (A05)

**`OMP_THREAD_LIMIT=1`.** O Tesseract 5 abre threads OpenMP dentro de cada
página. Com várias páginas ao mesmo tempo, essas threads disputam os núcleos
e o total piora (auditoria, seção 2.4). `TesseractEngine.__init__` faz
`os.environ.setdefault("OMP_THREAD_LIMIT", "1")`: um valor já definido no
ambiente é respeitado. O pytesseract passa `os.environ` ao binário a cada
chamada, então o ajuste vale para todo o processo, exportação incluída.

**Um laço só** (`ocr/paralelo.reconhecer_em_ordem`), usado por `scanned.py`
e por `hibrido.py`:

- a renderização fica em série, na thread que chama, porque o PyMuPDF não é
  thread-safe;
- o Tesseract roda num `ThreadPoolExecutor` de N threads (é um subprocesso,
  que não segura o GIL);
- os resultados saem na ordem das páginas, e `para_pontos` roda na thread
  que chama;
- ficam no máximo N+1 imagens vivas: N no OCR e 1 renderizada à espera;
- se uma página falha, as que não começaram são canceladas, as que estão
  rodando terminam, e o erro original sobe. Nenhuma thread nem Tesseract
  fica para trás.

**N** vem de `REDATOR_OCR_PARALELO` (inteiro ≥ 1; valor inválido impede a
subida do servidor). Padrão: `max(1, núcleos // REDATOR_MAX_JOBS)`, para
que os documentos simultâneos não disputem a CPU. Na máquina medida dá
4 // 2 = 2.

**A exportação continua em série.** A biblioteca tem `paralelo=1` por
padrão, e só o job passa N. A exportação roda no processo do servidor (A34),
e paralelizá-la ficou fora desta fase. Ela ganha o `OMP_THREAD_LIMIT=1`, o
tempo limite por página e uma mudança pequena: com 1 thread, a próxima
página é renderizada enquanto a atual está no OCR, então ficam 2 imagens
vivas em vez de 1.

### 2. Tempo limite (A16)

**Por página:** cada chamada do Tesseract tem `timeout=`,
`REDATOR_OCR_TIMEOUT` segundos (padrão 120). Ao estourar, o pytesseract mata
o processo e o job falha com `OCR da pagina X excedeu o tempo limite de N s`.
A página nunca é pulada: pular seria entregar uma página sem revisão.

**Por documento:** 60 s + 20 s por página, com teto de 3600 s. O despachante
não abre o PDF, porque o PyMuPDF fica fora do processo do servidor. O
processo do job conta as páginas e grava `paginas.txt` na pasta do job. O
despachante consulta a cada segundo: começa com o limite base de 60 s e
troca para o proporcional quando o arquivo aparece. `REDATOR_TIMEOUT_JOB`,
se definida, continua valendo como limite fixo. Ao estourar, a mensagem diz
o limite e o número de páginas e pede para dividir o PDF em partes menores.

### 3. Progresso por página (A07)

As funções de extração aceitam `ao_progresso(concluídas, total)`, chamado a
cada página entregue. O job grava `0,05 + 0,9 × concluídas/total` no
`estado.json`, com a mesma escrita atômica de sempre:

- no máximo uma gravação por segundo;
- sempre crescente;
- para em 0,95: o 1,0 sai só junto com PRONTO;
- se o `estado.json` estiver ocupado (`PermissionError` no Windows), aquela
  gravação é perdida e o job segue.

O frontend não muda: a barra já desenha `progresso`.

### 4. Medição

Ryzen 3 3200G, 4 núcleos, 3,4 GB de RAM, Windows 11, Tesseract 5.4.0. PDFs
sintéticos de 70 páginas (`tools/bench/gerar_fixtures.py`). O job inteiro
(`processar_documento`: extração e detecção) roda em processo, por
`tools/bench/fase1_job.py`. O pico de memória é o do processo do job somado
ao dos tesseracts, amostrado a cada 0,1 s. "Antes" é o código anterior a
esta fase, em série e com o OpenMP padrão.

| PDF | Execução | Tempo | s/página | × antes | Pico de memória |
|---|---|---:|---:|---:|---:|
| digitalizado_70 | antes | 450,9 s | 6,44 | 1,00× | 285 MB |
| | N = 1 | 560,6 s | 8,01 | 0,80× | 285 MB |
| | **N = 2 (padrão)** | **203,1 s** | **2,90** | **2,22×** | **471 MB** |
| | N = 3 | 167,1 s | 2,39 | 2,70× | 647 MB |
| | N = 4 | 127,5 s | 1,82 | 3,54× | 789 MB |
| misto_70 | antes | 283,0 s | 4,04 | 1,00× | 293 MB |
| | N = 1 | 197,0 s | 2,81 | 1,44× | 275 MB |
| | **N = 2 (padrão)** | **120,5 s** | **1,72** | **2,35×** | **457 MB** |
| | N = 3 | 145,2 s | 2,07 | 1,95× | 579 MB |
| | N = 4 | 106,4 s | 1,52 | 2,66× | 737 MB |

A máquina é ruidosa. Antes de cada execução da repetição abaixo havia de 470
a 600 MB de RAM livre (de 3,5 GB), com compressão de memória ativa, VS Code e
navegador abertos e carga de CPU de 15 a 57%. O mesmo código antigo deu de
390 a 451 s. Por isso o digitalizado_70 foi repetido com o antigo e o novo
alternados na mesma sessão, em duas rodadas, na ordem antes → N = 1 → N = 2:

| Rodada | Antes | N = 1 | N = 2 (padrão) | N = 2 × antes |
|---|---:|---:|---:|---:|
| 1 | 389,9 s (5,57 s/pág., 287 MB) | 381,9 s (5,46 s/pág., 299 MB) — 1,02× | 212,9 s (3,04 s/pág., 480 MB) | 1,83× |
| 2 | 399,7 s (5,71 s/pág., 285 MB) | 350,0 s (5,00 s/pág., 311 MB) — 1,14× | 177,1 s (2,53 s/pág., 518 MB) | 2,26× |
| Média | 394,8 s | 365,9 s — 1,08× | 195,0 s | 2,02× |

- **O N = 1 de 560,6 s da primeira tabela não se repetiu.** Alternado com o
  antigo, o N = 1 foi 2% e 14% mais rápido. Com `OMP_THREAD_LIMIT=1`, uma
  página por vez usa um núcleo só, e o ganho sobre o OpenMP padrão é pequeno
  nesta máquina: 1,08× aqui, 1,34× na auditoria e 1,44× no misto. Com
  N = 1, a página seguinte é renderizada enquanto a atual está no tesseract;
  o custo é uma imagem a mais no pico (de 285 para 299–311 MB).
- **Ganho com o N padrão:** de 1,83× a 2,35× nas medições, 2,02× na média
  alternada. O teto vem do próprio padrão: N = 2 usa metade dos 4 núcleos e
  deixa a outra metade para um segundo documento simultâneo
  (`REDATOR_MAX_JOBS=2`). Com `REDATOR_MAX_JOBS=1`, o padrão vira N = 4:
  3,54× e 2,66×.
- **Padrão mantido.** Com N = 2 o pico ficou entre 457 e 518 MB, abaixo de
  1 GB. Cada página a mais em paralelo soma de 140 a 190 MB (um tesseract e
  uma imagem).
- **`digital_70`**, sem imagem e portanto sem OCR, não muda: 3,3 s antes e
  3,4 s depois.
- **Progresso:** em todas as execuções, de 0,05 a 0,95 página a página, com
  gravações a pelo menos 1,01 s uma da outra e o 1,0 junto com PRONTO.

### 5. Equivalência

Os hashes por página de `text`, `char_boxes`, `low_confidence_words` e
`origem_ocr`, e a lista de entidades (tipo, início, fim, texto, caixas e os
demais campos), saíram iguais aos do código antigo em 10 execuções:
digitalizado_70 e misto_70 com N = 1, 2, 3 e 4, e digital_70 (sem OCR) com
N = 1 e 2. Foram 70/70 páginas em todos os casos, com 955, 972 e 990
entidades (`tools/bench/fase1_comparar.py`). As 6 execuções da repetição
(2 do código antigo, 4 do novo) também saíram idênticas à referência. Para PDFs reais,
`tools/bench/fase1_reais.py` faz a mesma comparação e imprime só contagens.

### 6. Testes

`tests/test_ocr_paralelo.py`, com motor de OCR falso:

- a ordem é preservada quando as páginas terminam fora de ordem;
- nunca há mais de N+1 imagens vivas (N = 1, 2 e 4);
- quando uma página falha, as demais são canceladas e o mesmo erro sobe;
  nenhuma thread `redator-ocr` sobra, nem quando o laço é abandonado no
  meio;
- digitalizado e híbrido com N > 1 dão o mesmo resultado que em série;
- o tempo limite da página vira falha do job (ERRO, sem `resultado.json`),
  com o número da página;
- `REDATOR_OCR_PARALELO` e `REDATOR_OCR_TIMEOUT` inválidos impedem a
  subida, e `OMP_THREAD_LIMIT` respeita o valor já definido;
- o progresso é crescente, gravado no máximo uma vez por segundo, nunca
  passa de 0,95 antes do PRONTO, e uma gravação perdida não para o job.

`tests/test_servidor.py`: o limite do documento acompanha as páginas
gravadas pelo filho, e vale a base quando ele não grava.

`tools/bench/` (`LEIAME.md`) tem os scripts de medição e de equivalência,
inclusive o que compara o código antigo com o novo em PDFs reais, imprimindo
só contagens.

## Fase 18 — Vazamentos e privacidade: tarja manual girada, anotações, temporários

Achados A02, A03, A04 e A19 da `AUDITORIA.md`. O A01 (falso "resto de CPF")
continua como estava. O frontend e o `dist` não mudam.

### 1. Tarja manual em página girada (A02)

A interface desenha no espaço da página exibida; a redação trabalha no
espaço sem rotação. `app._manuais_sem_rotacao` converte cada caixa com a
`derotation_matrix` da página, normaliza, recorta à página e descarta a que
fica vazia. Na página sem `/Rotate` a caixa passa igual.

A verificação ganhou o canal `tarja_manual`. Ela recebe as caixas **como
vieram da tela** (`tarjas_manuais_na_tela`) e as converte por conta própria,
com `Rect * derotation_matrix`, para um erro na conversão da API não se
esconder nela. Sob cada caixa:

- nenhum caractere com o **centro** dentro dela. Não é `get_text(clip=)`: o
  clip devolve o caractere que a caixa só raspa (menos de 1 pt), que a
  redação mantém, e reprovaria o que está certo. A redação remove a partir
  de cerca de 20% de sobreposição, então todo centro dentro some;
- a área renderizada a 72 dpi (encolhida 1 pt, por causa do
  antisserrilhado) toda preta, com as anotações. Isso pega a página
  digitalizada e também um carimbo ou destaque mantido por cima da tarja: o
  `apply_redactions` só apaga links sob a área, não as outras anotações.
  Esse último caso passa a reprovar; antes, saía com o carimbo à vista.

### 2. Anotações, miniaturas e marcadores (A03)

Incondicional, depois da limpeza de anexos e antes do save:

- **anotações de comentário** (`Text`, `Popup`, `FileAttachment`, `Sound`,
  `Movie`, `Redact` não aplicada, as de multimídia e qualquer uma oculta)
  saem inteiras;
- **anotações que desenham** (destaque, sublinhado, tachado, ondulado,
  tinta, carimbo, quadrado, círculo, linha, polígono, polilinha, `Caret` e
  `Watermark`) ficam com o mesmo desenho, sem `Contents`, `RC`, `T`, `Subj`,
  `Popup` e `IRT`. Apagar um carimbo ou uma assinatura à mão mudaria o
  documento em silêncio;
- **`FreeText`** fica com o texto que desenha (ele já passa pela detecção
  como texto da página) e perde autor e assunto;
- **`Link`** não é tocado (ver item 5);
- **miniaturas**: `/Thumb` sai de cada página;
- **marcadores**: todos, com `set_toc([])` e `/Outlines` nulo.

O `/Annots` é lido cru: a API do PyMuPDF não devolve `Popup` nem anotação
inline (`annot_xrefs` dá xref 0). A inline vira objeto próprio antes de ser
classificada. O objeto removido é esvaziado, além de sair do array: se outra
referência o segurasse (árvore de estrutura), ele sobreviveria ao save.

A verificação varre **todo objeto do arquivo**, e não o `/Annots`, e reprova
anotação de comentário, anotação com texto (na `FreeText`, só autor e
assunto), com `/Popup` ou oculta, anotação inline, qualquer `/Thumb` e
qualquer marcador (`/Outlines` no catálogo, objeto `/Type /Outlines` ou item
solto). `RelatorioRedacao` conta o que havia.

Um PDF sem nada disso sai byte a byte igual ao de antes, menos a segunda
metade do `/ID` do trailer, que o MuPDF sorteia a cada save.

### 3. Temporários e árvore de processos (A04)

O pytesseract grava a imagem da página e o texto reconhecido em
`tempfile.gettempdir()`. Agora:

- o job usa `<job>/tmp` (`tempfile.tempdir`) desde antes da primeira página,
  devolve o valor anterior e apaga a pasta ao sair. Se o filho é morto, a
  despachante apaga a pasta depois de encerrar a árvore;
- o servidor (OCR da exportação e upload acima de 1 MB) usa `<base>/tmp`,
  esvaziada na subida e apagada no desligamento. A pasta não tem forma de
  `job_id`, então purga e descarte a ignoram.

No Windows, cada filho de job entra num **Job Object** logo depois de nascer
(`api/arvore.py`, só `ctypes`). O encerramento à força (tempo limite ou
desligamento) usa `TerminateJobObject`, que derruba o filho e todo
`tesseract.exe` aberto por ele, sem a janela de corrida de um
`taskkill /T`. Com `KILL_ON_JOB_CLOSE`, fechar o Job Object (ou o servidor
morrer) também derruba o que sobrar. Se o Job Object não puder ser criado,
vale `taskkill /T /F /PID`. Fora do Windows, nada muda.

### 4. Mensagem de erro do job (A19)

O `erro` do `estado.json` e da API era `"<Tipo>: <mensagem>"`, e a mensagem
do PyMuPDF traz o caminho, com o usuário do Windows e o `job_id`. Agora é
fixa: PDF corrompido ou ilegível, protegido por senha, sem páginas (antes
virava PRONTO vazio), o tempo limite da Fase 17 (sem o prefixo do tipo) ou
"Falha ao processar o documento". O log registra só o tipo da exceção.

### 5. Fora do escopo, relatado

Destino de link (`/URI`, `mailto:`) não passa pela detecção nem pela
verificação: um link com CPF ou e-mail no endereço sai como entrou, e a
verificação aprova.

### 6. Medição

Scripts em `tools/bench/` (`LEIAME.md`): `bench_vazamentos.py` e `orfao.py`
(os da auditoria, que medem o código antigo e o novo), `fase2_vazamentos.py`,
`fase2_orfao.py` e `fase2_exportar.py`.

- `bench_vazamentos.py`: caso F, nota, marcador e miniatura passam de
  "CPF/alvo ainda no arquivo" a limpos, com a verificação aprovando.
- `fase2_orfao.py` (job real morto por tempo limite): de 4 `tesseract.exe`
  vivos e 12 `tess_*` no `%TEMP%` (ainda lá 16 s depois) para 0 e 0.
- OCR idêntico à referência da Fase 17 nos 3 PDFs sintéticos (70/70
  páginas, mesmas entidades).
- Exportação dos sintéticos, código antigo × novo: mesmo veredito, mesmo
  texto e mesma renderização por página, mesmos objetos e mesmos bytes
  antes do trailer.

## Fase 19 — Restos de CPF pela geometria, carimbo sobre tarja manual, links

Achado A01 da `AUDITORIA.md` e as duas pendências da Fase 18 (itens 1 e 5).

### 1. A01: o "resto de CPF" era a coluna ao lado, não dígito vazado

A tarja parcial deixa `.982.247-` visível, por política (item 2.5 do Manual
de Pseudonimização). `_restos_de_cpf` acusava qualquer dígito que viesse
depois do hífen (ou antes do primeiro ponto) na mesma linha do **texto**.
Numa tabela Nome | CPF | Matrícula | Valor, o próximo caractere é a
matrícula, a 51 pt do hífen (cerca de 9 larguras de dígito): os 288
"vazamentos" do `digital_70` e os 144 do `misto_70` eram todos assim. Nenhum
era dígito das pontas.

Agora o vizinho só conta se estiver **onde os dígitos ocultos estavam**. A
redação não reflui o texto, então um dígito que escapou fica no lugar dele.
`_vizinho_no_lugar_do_oculto` mede na página:

- o eixo da linha sai dos próprios dígitos do meio (centro do primeiro ao do
  último), o que serve também para página girada;
- o "passo" é a distância média, nesse eixo, entre centros de dígitos
  vizinhos do meio;
- o alcance de cada lado é o número de caracteres que o CPF **esperado**
  tinha daquele lado do meio, mais meio passo. No formato canônico: 2,5
  passos depois do hífen (o 1º DV fica a ~0,8 e o 2º a ~1,8; o próximo
  valor, depois de 2 dígitos e um espaço, a ~3,3 ou mais) e 3,5 antes do
  primeiro ponto (o 1º dígito a ~2,8; o valor anterior a ~4,3 ou mais). Um
  CPF escrito com espaços, como `5 2 9.982.247-25`, que o detector aceita,
  ganha 5,5 passos antes do meio: com o alcance fixo, o 1º dígito (a ~3,75)
  escapava da conferência (achado da revisão automática do PR);
- fora do eixo por mais de meia altura de caractere, não é a mesma linha.

**Não afrouxa o lado seguro.** Os 5 casos de sabotagem de
`test_verificacao.py` (inclusive `.982.247- 5`) continuam reprovando, e os
testes novos (`test_restos_de_cpf.py`) apagam a caixa de cada um dos 5
dígitos numa tabela (em página normal e girada de 90°) e antes de um
"7 dias": todos reprovam. Sem geometria utilizável (caixas degeneradas), vale
a regra antiga: dígito vizinho na linha reprova.

Testado e descartado na auditoria: comparar o vizinho com o dígito esperado
daquele CPF (cerca de 10% de falso alarme por lado).

### 2. Carimbo ou destaque sobre tarja manual: o revisor decide

Desde a Fase 18, uma anotação visual por cima de uma tarja manual reprova a
exportação (a área renderizada não fica preta). Isso continua: a redação
**não** apaga anotação visual sozinha, porque mudaria o documento em
silêncio. O que muda é que a revisão mostra o problema antes e oferece a
saída:

- `GET /api/documentos/{id}/anotacoes` lista as anotações que desenham e
  aparecem (as que a limpeza da Fase 18 mantém), com a caixa no espaço da
  página **exibida**, o mesmo das tarjas manuais. É lida do original a cada
  chamada; nada é guardado. A identidade é `(pagina, indice)`, o índice no
  `/Annots` cru, que não muda porque o original não muda;
- a interface cruza com as tarjas manuais ativas (encostar conta) e mostra,
  no painel, cada anotação em conflito com o botão **Remover anotação**
  (que alterna para **Manter anotação**). Na página, a anotação ganha um
  contorno tracejado vermelho, que vira hachurado cinza quando marcada para
  sair. O modal de finalização avisa que a exportação vai reprovar se
  sobrar conflito, e lista o que vai ser removido;
- `ExportarRequest.anotacoes_removidas` leva só as marcadas **que ainda
  estão em conflito**: se a tarja mudou de lugar, a marca antiga não vira
  remoção escondida;
- o servidor confere cada pedido contra a lista do original (400 se não
  for anotação visual; o job continua vivo) e `redigir_pdf`
  (`anotacoes_a_remover`) tira só aquelas, antes de qualquer redação. Uma
  nota de comentário, um `Popup` ou um índice inexistente também são
  recusados dentro de `redigir_pdf` (`ValueError`), e nada é gravado;
- `RelatorioRedacao.anotacoes_removidas_pelo_revisor` conta, e o log de
  exportação aprovada registra o número.

A verificação não mudou: continua independente e reprova qualquer anotação
que sobrar por cima de uma tarja manual.

### 3. Links: limitação conhecida, não tratada

O destino de um link (`/URI`, `mailto:`) não passa pela detecção nem pela
verificação. Um link cujo endereço tenha CPF ou e-mail sai como entrou, e a
verificação aprova. O texto **visível** do link é tratado normalmente (é
texto da página), e um link sob uma tarja é apagado pelo `apply_redactions`.
O risco é só o endereço escondido de um link fora de tarja. Decisão do DPO
(10/12/2026): registrar e não tratar por ora, pelo custo e pela raridade em
documento publicado. Se voltar, o caminho barato é passar cada `/URI` pela
detecção na verificação e, na redação, tirar o `/A` do link cujo destino
tenha entidade TARJAR.

### 4. Medição

`gerar_fixtures.py` e `fase2_exportar.py --so-veredito` (ver
`tools/bench/LEIAME.md`), código da Fase 18 × Fase 19:

| PDF | Fase 18 | Fase 19 |
| --- | --- | --- |
| `digital_70` | REPROVADO (500): 288 "restos de CPF", todos coluna vizinha | APROVADO |
| `misto_70` | REPROVADO (500): só "restos de CPF" (144 na auditoria) | APROVADO |

Testes: 50 novos (`test_restos_de_cpf.py`, `test_anotacao_sobre_tarja.py`).
Os 7 casos de "aprova" de `test_restos_de_cpf.py` falham com a
`verificacao.py` da Fase 18, e os 17 de "reprova" passam nas duas.

No Linux, `gerar_fixtures.py` precisa de outra fonte no lugar de
`C:\Windows\Fonts\arial.ttf`: a medição acima usou Liberation Sans só na
geração, sem mudar o script.

## Fase 20 — Exportação sem OCR do original, isolada, com prazo renovado

Achados A06, A08, A28 e A34 da `AUDITORIA.md` (a Fase 2 do plano dela). A
detecção, o perfil, a redação de cada página, a verificação e o frontend
não mudam; o `dist` também não. O PDF exportado é o mesmo de antes (item 6).

### 1. A extração do job vai para o disco (A06 b)

Até aqui a exportação fazia três leituras completas, uma atrás da outra,
no processo do servidor: X1 (`_entidades_conhecidas`, que reprocessa o
original para recuperar o `Entity` de cada id), X2 (`redigir_pdf`, que
extrai o original de novo) e X3 (a verificação, que lê o PDF tarjado). Num
digitalizado, X1 e X2 eram dois OCRs inteiros do original.

**Decisão do Gabriel (11/12/2026): gravar a extração do job.** O processo
do job grava `extracao.json.gz` na pasta do job, logo antes do PRONTO: o
texto de cada página, a caixa e a confiança de cada caractere, as palavras
de baixa confiança e a origem (nativo ou OCR). É exatamente a
`DocumentExtraction` que a detecção viu. X1 e X2 passam a lê-la, e o único
OCR da exportação é o X3, que continua: ele é o leitor independente do
resultado.

- **Formato** (`pdf/serializacao.py`): JSON compactado (gzip nível 1),
  com versão. O `float` sai pelo `json` do Python, que volta ao mesmo
  valor; a caixa volta a ser tupla; o caractere de cada caixa é gravado à
  parte do texto. Relida, a extração é **igual** à original, campo a campo
  (`==` das dataclasses), em PDF nativo, digitalizado e só imagem.
- **Amarrada ao original**: leva o `sha256` do `original.pdf`. Arquivo de
  outro PDF, de outra versão, corrompido ou ausente não é usado: a
  exportação extrai de novo do original, como antes desta fase, e o log diz
  por quê (sem conteúdo).
- **Privacidade**: é o mesmo dado pessoal que já estava na pasta do job
  (`original.pdf` e `resultado.json`), no mesmo lugar e com o mesmo prazo.
  Some no DELETE, no vencimento, depois do download e na subida e no
  desligamento do servidor, como todo o resto do job.
- **Falha ao gravar** (disco cheio, por exemplo) não derruba o job: fica o
  log, e a exportação extrai de novo.
- **Bônus**: a exportação deixa de depender de o OCR do original dar sempre
  o mesmo resultado. A conferência de `_entidades_conhecidas` (mesma
  quantidade e mesmo tipo por página) continua, agora sobre um texto que
  não muda.

`redigir_pdf` ganhou `extraido=` (opcional; sem ele, extrai como antes) e
`paralelo=` (só para o OCR da verificação). `verificar_redacao` ganhou
`paralelo=`.

### 2. A exportação num processo próprio (A06 d, A34)

`api/exportacao.py`. A validação do pedido (decisões, tipos, anotações a
remover, conversão das tarjas manuais) continua no servidor, antes de tudo:
um 400 não custa processo. Depois:

- **um processo filho por exportação**, por *spawn*, como os jobs. No
  Windows ele entra num Job Object, e o encerramento à força leva junto
  todo `tesseract.exe` dele (Fase 18). O filho devolve o
  `RelatorioRedacao` por um `Pipe`; numa falha, só o tipo da exceção;
- **tempo limite** igual ao do job para o mesmo número de páginas
  (`Config.timeout_do_job`: 60 s + 20 s por página, até 1 h). A exportação
  tem um OCR inteiro, como o job. Estourado: o filho morre, a resposta é
  **504** com o limite, e o job continua PRONTO para outra tentativa;
- **no máximo `REDATOR_MAX_EXPORTACOES` ao mesmo tempo** (padrão 1). A
  próxima espera a vez até o mesmo tempo limite; depois, **503**. Com o
  padrão, a memória de pico fica em 2 jobs + 1 exportação;
- **o OCR da verificação em paralelo**, com o N do job
  (`Config.ocr_paralelo_efetivo`). Até a Fase 19 ele rodava em série porque
  estava no processo do servidor; num processo próprio, vale o que a Fase
  17 já mediu: o N não muda o que é lido;
- **os temporários do OCR** ficam na pasta `tmp` do job e saem com ela, e
  também logo depois de um filho morto;
- **filho que morre** sem responder (crash nativo): **500** com mensagem
  fixa ("a exportacao falhou antes de terminar; o documento NAO foi
  exportado"). A interface mostra essa mensagem;
- **desligamento do servidor**: as exportações em andamento são encerradas
  antes dos jobs.

O log crítico por vazamento que `redigir_pdf` grava fica no filho, que não
tem log configurado (como o filho do job). O servidor continua registrando
a reprovação, com o número de vazamentos e as origens, e agora o tempo da
exportação aprovada.

Nos testes, a exportação roda no próprio processo (`tests/conftest.py`),
para os `monkeypatch` dos testes de redação valerem. O filho tem testes
próprios (`test_exportacao_isolada.py`): exporta de verdade, sai igual à
exportação no processo, é encerrado no tempo limite, morre sem responder e
é derrubado no desligamento.

### 3. Uma exportação por documento (A28)

Duas abas exportando o mesmo documento: a segunda recebe **409** ("este
documento ja esta sendo exportado"). A reserva vale do início da exportação
até o job ser apagado depois do download, para a segunda não regravar o
`redigido.pdf` que está sendo baixado. Qualquer falha (400, 500, 503, 504)
solta a reserva na hora.

### 4. Prazo renovado, com teto (A08)

Antes, o job vencia 30 min depois do upload, mesmo com alguém revisando.
Agora:

- **cada acesso da interface a um documento PRONTO** (estado, original,
  anotações, exportar) empurra o vencimento para agora + `REDATOR_API_TTL`
  (30 min);
- **teto**: `REDATOR_API_TTL_MAXIMO` (2 h) contadas do upload, gravado no
  estado como `expira_no_maximo_em`. Nenhum documento fica no servidor
  mais que isso, esteja alguém olhando ou não;
- só job PRONTO é renovado: antes disso o processo do job ainda reescreve o
  `estado.json`, e uma gravação do servidor poderia apagar o progresso ou o
  PRONTO;
- só regrava se o prazo andar pelo menos 1 min (a interface consulta várias
  vezes por minuto), e uma gravação que falha (arquivo ocupado no Windows)
  não derruba a consulta;
- **job sendo exportado não é apagado por vencimento**, nem pela varredura
  nem pela leitura: a exportação termina, e o job some logo depois do
  download.

A interface ainda não mostra quando o job vence; o campo `expira_em` já vem
renovado na resposta. Mostrar exige refazer o `dist` e ficou para a fase de
frontend.

### 5. Medição

Os 3 PDFs sintéticos de 70 páginas (`gerar_fixtures.py`), exportados pela
API com `fase2_exportar.py`: código da Fase 19 × Fase 20, a mesma decisão
sugerida para cada entidade e uma tarja manual na página 0. Máquina da
medição: contêiner Linux com 4 núcleos, 16 GB e Tesseract 5.3.4 (não é o PC
do Gabriel; a fonte do brasão no gerador foi a DejaVu Sans, sem mudar o
script). N = 2 (4 núcleos ÷ 2 jobs), nas duas versões do job e na
verificação da Fase 20.

| PDF | Job (F19 × F20) | Exportação, Fase 19 | Exportação, Fase 20 | Ganho |
|---|---:|---:|---:|---:|
| `digital_70` (sem OCR) | 1,4 s × 2,2 s | 6,2 s | 6,0 s | 1,0× |
| `misto_70` | 62,2 s × 58,2 s | 372,0 s | 69,5 s | 5,4× |
| `digitalizado_70` | 107,3 s × 114,4 s | 663,0 s | 136,3 s | 4,9× |

- **Mais que os 2/3 previstos.** A auditoria contava só X1 e X2 (−2/3). O
  resto vem da verificação, que agora lê 2 páginas por vez: das três
  passagens de OCR em série, sobrou uma, em paralelo.
- **No digital, empate.** Sem OCR, as duas extrações nativas poupadas
  (~2 s) pagam a subida do processo filho e a leitura do arquivo gravado.
- **No job**, gravar a extração custa pouco: no `digital_70` (182 mil
  caixas de caractere), 0,7 s para gravar e 0,8 s para ler, 2,6 MB. As
  diferenças do job na tabela estão dentro do ruído de uma execução.
- **No PC do Gabriel** (Windows, 11/12/2026), `digitalizado_70`, mesmo
  script: exportação de **784,3 s na Fase 19 para 89,1 s na Fase 20
  (8,8×)**, job de 89,7 s × 66,9 s, e o `--comparar` deu tudo `IGUAL`,
  inclusive os bytes antes do `trailer`.

### 6. Equivalência

Nos 3 PDFs, Fase 19 × Fase 20 (`fase2_exportar.py --comparar`):

- mesmo veredito (aprovado nos três) e mesmos vazamentos (nenhum);
- texto e renderização **iguais em 70/70 páginas**;
- mesmos objetos por tipo e mesmas chaves do `trailer`;
- **os mesmos bytes antes do `trailer`**: o PDF exportado é idêntico, menos
  o `/ID`, que o MuPDF sorteia a cada save.

Nos testes, a exportação com a extração gravada e a sem ela (apagada ou
corrompida, que cai na reextração) dão o mesmo texto e a mesma renderização
por página, em PDF nativo e digitalizado; e o filho dá o mesmo PDF que a
exportação no próprio processo.

### 7. Testes

43 novos, em três arquivos:

- `test_extracao_gravada.py`: a extração relida é igual à original (nativo,
  digitalizado, só imagem, palavras de baixa confiança); outra versão,
  outro PDF, arquivo corrompido ou incompleto são recusados; o job grava e
  a extração some com ele; falha ao gravar não derruba o job; **a
  exportação não chama a extração do original** (X1 e X2 trocados por uma
  função que falha); sem a extração, ou com ela corrompida, o PDF
  exportado é o mesmo (texto e renderização por página).
- `test_prazo_e_trava.py`: teto fixado no upload; renovação por estado,
  original e anotações; a resposta já traz o prazo novo; o teto segura; o
  job no teto vence mesmo sendo acessado; sem regravação a cada consulta;
  job em processamento e estado antigo sem teto não são renovados;
  arquivo ocupado não derruba a consulta; job vencido em exportação não é
  apagado; 409 na segunda exportação, inclusive duas abas ao mesmo tempo;
  a reserva sai na falha; 503, 504 e 500 com o job vivo; a fila desiste no
  tempo limite.
- `test_exportacao_isolada.py`: o filho de verdade (ver item 2).

A suíte segue com os mesmos 2 testes que só passam no Windows
(`test_remocao_levanta_erro_se_handle_nunca_libera` e
`test_purgar_expirados_pula_job_cuja_limpeza_falha_e_continua`: no Linux um
arquivo aberto não impede a remoção da pasta). Eles falham igual sem esta
fase.

### 8. Correções depois do primeiro teste no Windows

- **Espera da exportação presa no Windows.** No PC do Gabriel,
  `test_desligamento_derruba_a_exportacao_em_andamento` ficou 30 s
  esperando. No Windows, a ponta de escrita do `Pipe` vai para o filho como
  uma cópia que fica **no processo pai** até o filho assumi-la, na subida.
  O filho morto antes disso (o desligamento chegou enquanto ele ainda
  importava) nunca fecha o `Pipe`, e a espera ia até o tempo limite (no
  servidor, até 1 h segurando o desligamento). Agora a espera consulta a
  cada 0,5 s se o filho ainda vive; morto e sem resposta, é falha (ou fim
  do desligamento). Teste novo reproduz o caso em qualquer sistema: a ponta
  de escrita fica aberta no pai e o filho já morreu.
- **OCR de reserva fora da fila (revisão automática do PR 3).** Sem a
  extração gravada, `_entidades_conhecidas` refazia o OCR do original numa
  thread do servidor, sem fila nem tempo limite. Agora quem refaz é o
  exportador (`preparar_extracao`), num processo filho, ocupando uma vaga e
  com o mesmo tempo limite; o filho grava `extracao.json.gz`, e o servidor
  só detecta sobre ela. Se nem assim houver extração (disco recusando a
  gravação), a exportação falha com a mensagem fixa e o job fica para outra
  tentativa.

### 9. A tela diz o que reprovou, e onde

Pedido do Gabriel no primeiro teste com um PDF real, que a verificação
reprovou (`texto: 1 tipo(s)`, também na Fase 19): a tela dizia só "a
verificação reprovou", sem dizer o quê nem onde corrigir.

- `VazamentoDetectado` ganhou `caixas`: as caixas do trecho achado no
  resultado, no espaço sem rotação da página. O canal de texto preenche
  (valor re-detectado, dígito de CPF que escapou da tarja parcial, meio de
  tarja inteira), e a tarja manual que falhou também. Metadado, anexo,
  marcador e afins não têm lugar na página e vêm sem caixas. Nenhuma
  decisão da verificação depende delas.
- A resposta 500 da exportação passa a trazer `caixas` em cada vazamento,
  já no espaço da tela (`rotation_matrix` da página, como `jobs._converter`).
  Nunca o valor: `detalhe` já saía sem ele. Se o original não abrir, as
  caixas saem vazias e página e motivo continuam.
- A interface lista cada achado (tipo, página e o motivo em português), com
  "Ver na página", que fecha o modal e leva até o lugar, contornado em
  vermelho. A lista fica no topo da revisão até a próxima tentativa, para o
  revisor desenhar a tarja manual por cima e exportar de novo.
- Testes em `tests/test_vazamento_na_tela.py`: o CPF que voltou traz as
  caixas de onde está; a conversão para a tela nas 4 rotações; a resposta
  500 da tarja manual sabotada aponta a caixa desenhada; e o valor não sai.

## Fase 21 — Qualidade da detecção (A09, A10, A12, A13, A14)

Achados A09, A10, A12, A13 e A14 da `AUDITORIA.md` (a Fase 3 do plano dela).
Critério: recall por tipo igual ou maior no golden set e no gabarito
sintético; falsos positivos novos listados para o Gabriel aceitar; falsos
positivos eliminados contados. A remodelação visual pedida junto vem numa
etapa separada, com protótipo antes.

Medição: `tools/fase21/medir.py` (golden set, OCR das 70 páginas do
`digitalizado_70.pdf` contra o texto nativo do `digital_70.pdf`, e uma sonda
com os casos da auditoria). Tudo sintético.

| Medida | Antes | Depois |
|---|---|---|
| Golden set, todos os tipos | sem FN novo, 1 FP aceito | igual, 0 FP |
| OCR: EMAIL | 0/70 | 70/70 |
| OCR: RG | 60/70 | 70/70 |
| OCR: demais tipos | iguais | iguais (CNPJ 69/70: dígito lido errado, DV não fecha) |
| Sonda da auditoria | 4/27 | 27/27 |
| 2000 chaves de NF-e: detecções | 414 | 0 |
| 2000 linhas de boleto: detecções | 301 | 0 |

### 1. A12: CPF e RG com ruído de leitura

`detectors/ruido.py`. Espaço junto ao ponto ou ao hífen (`529. 982.247-25`,
`247 - 25`, `37.1 67.933-5`) e a letra O no lugar do zero. Só com rótulo
(CPF: o rótulo governa o número, como na Fase 13; RG: âncora de RG) e, no
CPF, com o DV fechando. Sai para revisão e com `validated=False`. A tarja
segue a regra de sempre (item 10): parcial em texto nativo com DV que fecha
(a máscara conta dígitos e pula espaço e quebra), inteira com a letra O.

### 2. A12: outras formas

- RG: DV opcional na forma pontuada (`12.345.678`, `1.234.567`) e UF colada
  antes (`MG-12.345.678`, a UF fora do span). Sem DV, a forma pontuada não
  pega o começo de um RG cujo DV o OCR separou (`35.501.201 -9`).
- Data de nascimento: ano com 2 dígitos, por extenso, rótulos `DN` e `D.N.`.
- CEP antigo `18.045-310`, só com rótulo ou vizinhança de endereço.
- `CID10` como âncora de CID.
- Telefone com DDD `(015)`; sem DDD (`3222-1234`) só com rótulo de telefone.

### 3. A09: e-mail de OCR

O Tesseract do Linux lê o `@` desta fonte como `D`; a auditoria, no Windows,
viu `Q` e `Q&`. Sem rótulo, aceitam-se as trocas `&`, `Q&`, `&Q`, `Q`, `(@`,
`©` e `®`. Com o rótulo `e-mail` logo antes, qualquer palavra com nome,
um caractere e domínio com TLD (sem `www.`/`http`). Só em texto de OCR, sempre
para revisão. Tetos de tamanho e busca a partir do rótulo mantêm a regex
linear em texto patológico.

### 4. A13: menos falsos positivos

- Chave de NF-e (44 dígitos) e linha digitável de boleto (47 e 48 dígitos):
  `redator/formatos_fixos.py`. Toda entidade inteiramente dentro de uma delas
  é descartada em `detect_all`.
- CEP: oito dígitos corridos e a forma antiga só com rótulo `CEP` ou
  vizinhança de endereço. Com hífen e sem contexto continua fraco e para
  revisão. Sumiu o FP aceito `18035000` do golden set.
- Telefone de 10 ou 11 dígitos corridos só com rótulo. No bench sintético
  sumiram 7 "telefones" que eram `Código interno` na linha de cima.
- `na conta 2025`, `levando em conta 2024`: ano depois de "conta" usada como
  palavra comum não é conta.

### 5. A10: imagem pequena vai para o OCR

`AREA_MINIMA_IMAGEM` de 2% para 0,2%, com altura mínima de 6 pt. O CPF numa
imagem de 240×24 pt (1,15%) agora é lido, tarjado e aprovado (teste com o
Tesseract de verdade). Cada região a mais custa ao menos ~0,5 s;
`tools/fase21/regioes.py` conta, sem OCR, quantas regiões a mais cada PDF
real teria. Falta medir nos PDFs reais.

### 6. A14: endereço

Decisão do Gabriel (11/12/2026): aviso mais um detector simples.
`detectors/endereco.py`: tipo de logradouro + nome curto + número ou `s/n`,
com complemento (apto, casa, bloco, sala…). Confiança 0,5, sempre para
revisão. ENDERECO passa de método NER (que nunca existiu) para PADRAO. O
README e a legenda da tela dizem o que fica de fora: bairro, cidade e
endereço sem tipo de logradouro ou sem número.

Endereço de órgão ou empresa também é sinalizado (no golden set, `Avenida
das Instituições, nº 450` do ofício e do contrato). Por isso, depois do PR
#8, o Gabriel decidiu (11/12/2026) que endereço é **sugestão**: ENDERECO
passa a PUBLICAR no perfil. Chega na tela sem tarja, no grupo "Publicados
pelo perfil", e quem revisa marca para tarjar. Como todo PUBLICAR, não
entra na busca da verificação. O teste da ata real (`test_perfil.py`) deixa
o endereço fora da conta, mas exige que nenhum saia TARJAR. Nenhum outro
tipo ganhou detecção em texto sem dado.

### 7. Testes

`tests/test_fase21_deteccao.py`: cada forma nova, o que continua de fora
(sem rótulo, DV que não fecha, site no lugar de e-mail, data sem rótulo), 300
chaves e linhas aleatórias sem nenhuma detecção, e ponta a ponta (tarjado e
aprovado na verificação). `test_hibrido.py` troca o teste dos 2% pelos novos
limites. Os dois testes de `test_api.py` que dependem de permissão de arquivo
falham rodando como root no container, antes e depois desta fase.

### 8. Correção depois do PR #8

A revisão automática apontou que `RUA DAS FLORES, 100` (tudo em maiúsculas,
comum em formulário e OCR) não casava. O tipo de logradouro e o `nº` passam
a valer em qualquer caixa; o nome continua exigindo maiúscula ou dígito,
para "a rua estava fechada em 2025" não virar endereço.

### 9. Leitura do estado no Windows

No PC do Gabriel, `test_tempo_limite_do_job_derruba_o_neto_e_apaga_os_temporarios`
falhou uma vez com `PermissionError` ao ler `estado.json`: a leitura caiu no
instante do `os.replace` do processo filho. A gravação já tentava de novo
(Fase 10); a leitura não. `ler_estado` passa a tentar de novo as mesmas 5
vezes, com 0,1 s entre elas, e só então deixa o erro subir. Não é da Fase 21:
a corrida existia antes, e a consulta de estado do servidor podia dar 500 do
mesmo jeito.

### 10. O CPF que escapou no teste.pdf: partido em duas linhas

O `tools/diagnosticar_pdf.py` no `teste.pdf` real do Gabriel mostrou o único
CPF não detectado: forma `###.###.###-{U+000A}##`, DV fechando. A
diagramação partiu a linha logo depois do hífen. Os outros 44 trechos com
cara de CPF eram CPFs detectados ou números de outra forma, sem DV de CPF.

- O detector de ruído (item 1) aceita uma quebra de linha como aceita o
  espaço. Com rótulo de CPF governando, vale qualquer forma: os 5 casos de
  `doc_teste_1_cpf_quebrado.txt`, que eram `esperado_fase: 2` desde o começo,
  agora são cobrados pelo golden set.
- Sem rótulo, só a forma completa `###.###.###-##` com a quebra logo depois
  de um separador. É o que o detector de CPF já aceita sem rótulo, mais a
  quebra da diagramação. Linha em branco no meio, ou mais de uma quebra, não.
- Sai para revisão. A tarja é a parcial de sempre: a máscara conta dígitos,
  pula a quebra, e o meio (`.982.247-`) fica visível como em qualquer CPF
  nativo. A verificação aprova (teste ponta a ponta com o CPF em duas linhas).

### 11. Tela de revisão nova (visual)

Pedido do Gabriel: sem a lista gigante de tarjas ao lado, só quantos de cada
tipo e o total; andar item a item com setas, indo até a página, "parecido
com o Word". Protótipo aprovado antes de mexer no código.

- **Barra de navegação** acima das páginas, no jeito do "Localizar" do Word:
  filtro (Todos, Para conferir, ou um tipo), setas ↑ ↓, "N de total", o tipo,
  a página, o motivo e o valor do item atual, e o botão Tarjar / Não tarjar.
  Atalhos: ↑ ↓ (ou ← →, N / P) andam, Espaço tarja ou solta. A ordem é a de
  leitura (página, depois de cima para baixo). Ir a um item seleciona a
  tarja, rola a página até ela e conta como "vista", porque o valor aparece
  na barra. Os atalhos não valem com o foco num campo nem com modal aberto.
- **Painel**: três números (vão ser tarjadas, ficam visíveis, falta conferir),
  a contagem por tipo com o total, e a legenda recolhida. Clicar num tipo
  filtra a navegação por ele e mostra "Tarjar todos / Não tarjar todos" só
  dele. Nomes legíveis (E-mail, Endereço, Tarja manual) em toda a tela.
- **Barra de cima**: zoom, tarja manual (T) e Finalizar revisão saíram do
  painel.
- **Avisos** no topo, um bloco por problema, cada um com a sua ação ("Ver na
  página", "Remover do PDF" para o carimbo que encosta em tarja manual).
- **Finalizar**: três números, tabela com nomes legíveis (Tarjados /
  Visíveis), um único bloco vermelho com o que reprova e "Ver na página" em
  cada achado. O Confirmar fica travado enquanto há anotação que vai
  reprovar, e depois de uma reprovação até alguma decisão mudar (exportar a
  mesma revisão de novo reprovaria igual).
- Nada mudou no que vai ao servidor: `montarDecisoes` é o mesmo.

---

## Fase 22 — Rodapé de assinatura eletrônica: link de validação, hash e QR code

Pedido do Gabriel (17/12/2026): o rodapé de assinatura do 1Doc/valida.ae
("Assinado com Assinatura Eletrônica... Hash SHA256 do original... Link de
validação: https://valida.ae/...", com um QR code ao lado) leva ao documento
ORIGINAL, sem tarja. Publicar o PDF tarjado com isso à mostra anula a tarja.

### 1. Texto: dois tipos novos, tarjados por padrão

`redator.detectors.validacao`:

- **`LINK_VALIDACAO`**: URL num domínio de validação conhecido (`valida.ae`,
  `1doc.com.br`, `1doc.app`) ou URL qualquer com palavra de validação até
  ~160 caracteres antes (validação, autenticidade, conferir, verificar,
  assinado eletronicamente...). Pega também o link do SEI
  (`controlador_externo.php?acao=documento_conferir`). URL solta, sem esse
  contexto (o site do órgão), não é tocada.
- **`CODIGO_VALIDACAO`**: o hash do original (corrida de 32+ caracteres hex
  com letra e dígito), o código verificador e o CRC do SEI, e "código de
  validação/autenticação: X".
- Link ou hash partido numa quebra de linha entra inteiro, desde que a
  continuação tenha dígito ("de", "cafe" na linha de baixo são palavras).
- Escolha sem pergunta: o **hash também é tarjado** por padrão. Sozinho ele
  não abre o original, mas o validador pode aceitar busca por hash, e no
  documento tarjado ele não serve para mais nada. O revisor solta se quiser.
- A anotação de link clicável (`/Link`) em cima do texto tarjado já sai junto
  (mecanismo da Fase 19), então o link deixa de ser clicável também.

### 2. QR code: busca dos três "olhos", sem dependência nova

`redator.pdf.qr`, Python puro sobre a página renderizada em cinza a 300 dpi:

- Só se varre onde um QR pode estar: a caixa de cada imagem (na página
  digitalizada, a página inteira) e cada grupo de desenhos vetoriais
  (`cluster_drawings`). Texto nunca é QR.
- Olho = 1:1:3:1:1 numa linha, confirmado na coluna e de novo na linha.
  Três olhos de módulo parecido em L formam o QR; as duas linhas de
  sincronismo (escuro/claro alternado) precisam bater em 80%, o que tira o
  falso positivo de ruído, retícula e letra grossa.
- O conteúdo NÃO é lido: todo QR chega como tarja `QR_CODE`, TARJAR por
  padrão; o revisor libera o que quiser publicar.
- Custo medido: ~0,02 s por página digital, ~0,2–0,4 s por página
  digitalizada; o pior caso (página inteira de ruído) ~1,6 s.

### 3. Como o QR passa pela API

- `QR_CODE` não é `EntityType` (não tem texto nem span). Vai no
  `resultado.json` como `EntidadeResponse` com a caixa no espaço da TELA,
  depois das entidades de texto da página.
- Exportação: a decisão do QR é obrigatória como a de qualquer entidade.
  Com TARJAR, a caixa GRAVADA pelo servidor (nunca a do pedido) entra junto
  das tarjas manuais: mesma conversão de rotação, mesma verificação de área
  toda preta. O casamento das entidades de texto com a detecção refeita pula
  os QR.
- Tela: só nomes novos ("Link de validação", "Hash/código de validação",
  "QR code") e o motivo de cada um na barra de navegação.

Testes: `tests/test_validacao_e_qr.py` (QR em imagem e vetor, 4 rotações,
página digitalizada, sem falso positivo em ruído/tabuleiro, e de ponta a
ponta pela API: o PDF baixado não tem link, hash, QR legível nem `/Link`).

---

## Fase 23 — IP do registro de assinatura do Autentique

Pedido do Gabriel (23/12/2026): a maioria dos documentos é assinada pelo
Autentique, que anexa um bloco com IP, porta, navegador, sistema e
localização de quem assinou.

- **`ENDERECO_IP`** (`redator.detectors.ip`), TARJAR por padrão. IPv4 e IPv6,
  inclusive IPv6 partido numa quebra de linha.
- **Porta e latitude/longitude ficam visíveis**, por decisão dele, como
  navegador, sistema e precisão. Não há detector para elas; se um dia for
  preciso, a tarja manual resolve no caso a caso.
- Com rótulo ("Endereço de IP", "IP") logo antes, vale qualquer endereço
  bem-formado. Sem rótulo colado, só IPv4 com dois grupos de três dígitos ou
  IPv6, e sai para revisão: `3.3.90.39` é natureza de despesa e `1.2.3.4` é
  cláusula.
- IP de rede interna (`192.168.x.x`, `10.x.x.x`...) não é detectado: é de
  equipamento e não identifica pessoa. Era a pendência registrada em
  `negativo_ambiguos.txt`; o IP público de lá passou para `doc_teste_1_ip.txt`.

Testes: `tests/test_ip.py`, com o bloco do Autentique imitado em PDF e
exportado pela API.

### 4. O hash do original vira sugestão (23/12/2026)

Decisão do Gabriel: o hash não precisa ser tarjado. É uma impressão digital
do arquivo original, sem dado pessoal, e sozinho não abre o documento;
visível, ainda serve para conferir se uma cópia do original é autêntica.

- Tipo próprio, `HASH_ORIGINAL`, com PUBLICAR no perfil (como o endereço):
  chega na revisão sinalizado e sem tarja, e o revisor tarja se quiser.
- `CODIGO_VALIDACAO` fica só com o código verificador e o CRC do SEI e o
  "código de validação/autenticação", que continuam tarjados: com eles se
  chega ao original. Link e QR também continuam tarjados.
- Tela: "Hash do original (sugestão)", e os tipos de sugestão saem de uma
  lista só (`TIPOS_SUGESTAO`) em vez de `ENDERECO` repetido.

### 5. A caixa branca do carimbo não some mais (23/12/2026)

O Autentique carimba o rodapé sobre uma caixa branca de cantos arredondados,
que esconde o rodapé do papel timbrado. A tarja do link encostava na caixa, e
`REMOVE_IF_TOUCHED` a apagava inteira: no PDF exportado, os dois textos
apareciam misturados. Já acontecia desde a Fase 22; com o hash sem tarja
(item 4), ficou mais visível.

- `redator.pdf.fundo` poupa uma forma só se ela for UM retângulo (reto ou
  arredondado) e maior que cada tarja em que encosta, na largura e na altura.
  Uma forma assim não carrega o dado tarjado. Todo o resto continua saindo:
  QR, barra, sublinhado, letra vetorizada, retângulo do tamanho do dado.
- Na dúvida (outro desenho com a mesma caixa), sai.
- Página sem caixa a poupar segue pelo `apply_redactions` de antes.
- O PyMuPDF não tem essa opção: o módulo usa o filtro de conteúdo do MuPDF,
  com `_make_PdfFilterOptions` e `_pdf_page`, que são internos do PyMuPDF. Ao
  atualizar o PyMuPDF, rodar `tests/test_fundo_do_carimbo.py`.

Conferido num contrato real do Autentique (9 páginas): a única diferença para
a exportação anterior são as caixas de volta; texto extraído idêntico.

### 6. O código do link nas páginas de auditoria volta a ser tarjado (23/12/2026)

As páginas de auditoria do Autentique repetem o código do link valida.ae no
"Identificador" do topo e no rodapé. Ele parece um hash, e por isso o item 4
o tinha soltado junto; mas com ele se remonta o link tarjado. Sai como
`CODIGO_VALIDACAO` (TARJAR) quando vem logo depois de "Identificador:" ou de
"autentique.com.br", ou quando é o código de um link da mesma página. O hash
do original continua sugestão.
