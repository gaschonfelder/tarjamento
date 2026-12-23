# redator

Ferramenta de tarja de dados pessoais em documentos administrativos do
FUNSERV. Detecta dados pessoais em texto, PDF nativo e PDF digitalizado (OCR),
e marca onde cada um está na página.

**Tipos detectados:** CPF, CPF já mascarado, CNPJ, RG, PIS/PASEP/NIT/NIS
(**só com rótulo**), título de eleitor, Cartão Nacional de Saúde (CNS),
número de processo (CNJ), cartão de crédito, e-mail, telefone, CEP, data de
nascimento, agência e conta, chave PIX, CID e endereço de IP (o do registro
de assinatura do Autentique e parecidos). **CNH não é detectada** (Fase
10 do `DECISOES.md`): um número de CNH no documento precisa de tarja manual
na revisão.

**PIS/NIS sem rótulo não é detectado** (Fase 14, decisão do DPO). O PIS só
é reconhecido com o rótulo antes do número: logo antes (`PIS:`, `PIS/PASEP`,
`NIT`, `NIS nº`...) ou um pouco antes, na mesma linha ou no cabeçalho da
linha de cima (`PIS do servidor João: …`), desde que entre o rótulo e o
número não haja outro número nem palavra como "protocolo" ou "código".
**Um PIS, PASEP, NIT ou NIS sem rótulo, ou com o rótulo depois do número,
precisa ser tarjado à mão pelo revisor**, com **Adicionar tarja manual**.

As decisões de projeto e as limitações conhecidas estão em
[`DECISOES.md`](DECISOES.md).

## Política de CPF

Em PDF nativo, o CPF sai no formato **`***.456.789-**`**: os 3 primeiros e
os 2 últimos dígitos são removidos do documento e cobertos por tarja preta,
e os 6 do meio e a pontuação continuam legíveis (no texto extraído sobra
`.456.789-`). É a política do Manual de Pseudonimização da FUNSERV (jun/2026,
item 2.5), por decisão do DPO (Fase 9 do `DECISOES.md`, que reverteu a tarja
total da Fase 7). A verificação pós-redação reprova o documento se qualquer
um dos 5 dígitos ocultos sobrar.

Na tela de revisão, o CPF de tarja parcial aparece como **uma caixa sobre o
campo inteiro**: é nela que se clica, aceita ou rejeita. Só as pontas (os 3
primeiros e os 2 últimos dígitos) ficam preenchidas, porque são elas que
saem tarjadas. O meio fica só com contorno, porque continua visível no PDF
final. O tooltip e a legenda dizem isso (Fase 15 do `DECISOES.md`). Isso
vale a partir do próximo build da interface; um `dist` anterior continua
funcionando e mostra uma caixa por dígito oculto.

- **PDF digitalizado (OCR):** o CPF é tarjado **inteiro**. O OCR não dá
  posição por caractere, então não há como isolar os 5 dígitos.
- **CPF que já chega mascarado no original** (`***.982.247-**`): não é
  redigido automaticamente, só sinalizado para o revisor, que decide se marca
  uma tarja manual por cima.

E-mail e telefone são sempre tarjados inteiros; nome, CNPJ e número de
processo (CNJ) são publicados. Na tela de revisão, CNPJ e processo já chegam
como "não tarjar", no grupo recolhido **Publicados pelo perfil**, e podem ser
tarjados um a um se for o caso (o CNPJ de um MEI, por exemplo).

- **Endereço:** é só sugestão. O logradouro com número (`Rua das Acácias,
  nº 184, apto 32`, `Av. Brasil, 1500`, `Estrada do Campo, s/n`) chega
  sinalizado mas **sem tarja**, no grupo **Publicados pelo perfil**; quem
  revisa marca para tarjar (inteiro) o que for pessoal. **Bairro, cidade e
  endereço escrito sem "Rua/Av./Travessa…" ou sem número não são
  detectados** e precisam de tarja manual (Fase 21 do `DECISOES.md`).
- **CPF e RG com espaço, quebra de linha ou letra O no meio**
  (`529. 982.247-25`, `3O1.4O2.5O3-87`, comum em OCR): saem para revisão, só
  com o rótulo do tipo logo antes e, no CPF, com o DV fechando. O CPF com
  espaço ou quebra segue a tarja parcial; com a letra O, tarja inteira.
- **CPF com dígito verificador inválido:** com o rótulo "CPF" logo antes
  (`CPF:`, `CPF nº`, `CPF-`, `CPF/MF`, `inscrito no CPF sob o nº`), sai como
  CPF sinalizado para revisão e com tarja **inteira** — pode ser um CPF
  digitado errado, ou outro número.
- **Seleção em grupo:** a seção "Por tipo" do painel tem **Tarjar todos** e
  **Não tarjar todos** para cada tipo. Deixar valores visíveis pede
  confirmação.

### Tipo errado na revisão (CPF × PIS)

CPF e PIS têm 11 dígitos e dígito verificador, e um número pode fechar os
dois. O detector decide pelo rótulo mais próximo, e sinaliza para revisão
(tarja âmbar) quando a escolha é frágil: sem rótulo, com `CPF/PIS:` ou
cabeçalho de tabela, ou com o rótulo de um tipo diante do DV do outro.

Na tela de revisão, selecione a tarja e troque o tipo no seletor: a tarja
passa a seguir a política do tipo escolhido (um PIS trocado para CPF sai
`***.456.789-**`). A troca só é oferecida entre identificadores tarjados
(CPF, PIS, RG, CNS, título de eleitor) e, para CPF, só se o número fechar o
DV de CPF. **Troque só com certeza:** um PIS trocado para CPF por engano
fica com 6 dígitos visíveis (Fase 12 do `DECISOES.md`).

As bordas de uma tarja detectada não se ajustam; para cobrir mais texto,
use **Adicionar tarja manual**.

## Requisitos

- Python 3.12+
- [uv](https://docs.astral.sh/uv/)
- Node.js 22.13+ **só para gerar o build da interface** (`frontend/dist`).
  Não é preciso em produção, e o build pode ser gerado em outra máquina e
  copiado.

Não há Redis, WSL, Docker nem fila externa: tudo roda num processo só
(Fase 8 do `DECISOES.md`).

```sh
uv sync
uv run pytest
```

## Dependência de sistema: Tesseract (só para OCR)

O OCR usa o [Tesseract](https://github.com/tesseract-ocr/tesseract) por meio
do `pytesseract`. **O binário do Tesseract e o pacote de idioma português
não são dependências Python** — `uv sync` não os instala. Sem eles tudo o
que não é OCR funciona normalmente, e os testes de OCR que precisam do
binário são **pulados** com a mensagem
`Tesseract não encontrado — instale e configure para rodar este teste`.

### Debian / Ubuntu

```sh
sudo apt-get update
sudo apt-get install -y tesseract-ocr tesseract-ocr-por
tesseract --list-langs   # precisa listar "por"
```

### Windows

O instalador oficial é o da UB-Mannheim, disponível pelo winget. Ele exige
elevação (UAC), então rode num PowerShell **como administrador**:

```powershell
winget install --id UB-Mannheim.TesseractOCR --exact --accept-source-agreements --accept-package-agreements
```

A instalação silenciosa costuma trazer só `eng` e `osd`. Para o português,
baixe o `por.traineddata` do repositório oficial e coloque-o numa pasta
`tessdata`. A pasta do instalador fica em `C:\Program Files\Tesseract-OCR\tessdata`
e também exige elevação para receber arquivos; a alternativa sem elevação é
uma pasta no seu perfil, que o projeto reconhece sozinho:

```powershell
New-Item -ItemType Directory -Force "$env:LOCALAPPDATA\tessdata" | Out-Null
uv run python -c "import urllib.request,os; urllib.request.urlretrieve('https://github.com/tesseract-ocr/tessdata/raw/main/por.traineddata', os.path.join(os.environ['LOCALAPPDATA'],'tessdata','por.traineddata'))"
& "C:\Program Files\Tesseract-OCR\tesseract.exe" --tessdata-dir "$env:LOCALAPPDATA\tessdata" --list-langs
```

(O `Invoke-WebRequest` do PowerShell 5.1 falha no GitHub por TLS antigo; por
isso o download acima é feito pelo Python do projeto.)

### Como o projeto encontra o Tesseract

`redator.ocr.TesseractEngine` procura o binário nesta ordem: a variável de
ambiente `TESSERACT_CMD`, o `PATH`, e os locais usuais do instalador no
Windows. Para os idiomas: se `TESSDATA_PREFIX` estiver definida, o próprio
Tesseract a usa; senão, `%LOCALAPPDATA%\tessdata` é usada quando existir.
Os dois podem ser passados explicitamente ao construir o motor
(`tesseract_cmd=`, `tessdata_dir=`).

## Rodar num PC ou servidor Windows

Tudo em PowerShell 5.1, na pasta do projeto. O servidor é **um processo
só**: a API, a interface e o processamento dos documentos (cada documento
roda num processo filho temporário, que o próprio servidor cria e encerra).

### 1. Instalar o uv (uma vez)

```powershell
winget install --id astral-sh.uv --exact --accept-source-agreements --accept-package-agreements
```

Feche e abra o terminal, e confira com `uv --version`.

### 2. Dependências Python

```powershell
uv sync
```

### 3. Gerar a interface (só onde houver Node)

O Node.js só é usado aqui. Numa máquina sem Node, gere o build em outra e
copie a pasta `frontend\dist` para o mesmo lugar.

```powershell
winget install --id OpenJS.NodeJS.LTS --exact --accept-source-agreements --accept-package-agreements
# feche e abra o terminal
cd frontend
npm ci
npm run build
cd ..
```

Sem `frontend\dist`, o servidor sobe do mesmo jeito, só com a API, e avisa
no log.

### 4. Definir as variáveis e subir

O `iniciar.ps1` define os padrões e sobe o servidor. Edite o topo dele (ou
defina as variáveis antes) e rode:

```powershell
powershell -ExecutionPolicy Bypass -File .\iniciar.ps1
```

- Com `REDATOR_API_HOST=127.0.0.1` (o padrão), só esta máquina acessa, sem
  login. Abra `http://127.0.0.1:8731/`.
- Para a rede interna, defina `REDATOR_API_HOST` com o IP desta máquina (ou
  `0.0.0.0`). Aí **o login é obrigatório**: o script pede a senha (sem eco)
  se `REDATOR_SENHA` não estiver definida, e o servidor **se recusa a subir**
  fora de loopback sem senha. Os colegas acessam `http://<ip>:8731/` e o
  navegador pede usuário (`REDATOR_USUARIO`, padrão `redator`) e senha.

Nunca escreva a senha no `iniciar.ps1`, no README ou em outro arquivo
versionado.

Para parar: `Ctrl+C` no terminal. Se outra instância já estiver usando a
mesma pasta de jobs, a segunda se recusa a subir (código de saída 3).

**Desligar o servidor descarta todos os documentos em revisão**, exportados ou não (Fase 11 do `DECISOES.md`).

### Variáveis de ambiente

Todas opcionais, com padrão seguro (`src/redator/api/config.py`).

| Variável | Padrão | O que é |
|---|---|---|
| `REDATOR_API_HOST` | `127.0.0.1` | Endereço de escuta. Fora de loopback, exige senha. |
| `REDATOR_API_PORT` | `8731` | Porta. |
| `REDATOR_USUARIO` | `redator` | Usuário do login. |
| `REDATOR_SENHA` | — | Senha do login. Vazia = login desligado (só loopback). |
| `REDATOR_API_DIR` | `%LOCALAPPDATA%\redator\jobs` | Jobs em andamento (PDF e resultado). |
| `REDATOR_LOG_DIR` | `%LOCALAPPDATA%\redator\logs` | Log com rotação (`redator.log`). |
| `REDATOR_MAX_JOBS` | `2` | Documentos processados ao mesmo tempo. |
| `REDATOR_OCR_PARALELO` | núcleos ÷ `REDATOR_MAX_JOBS` | Páginas lidas pelo OCR ao mesmo tempo, em cada documento (inteiro ≥ 1). |
| `REDATOR_OCR_TIMEOUT` | `120` | Segundos que o Tesseract pode levar numa página (ou imagem). |
| `REDATOR_TIMEOUT_JOB` | proporcional | Sem a variável: 60 s + 20 s por página, até 3600 s. Com ela, esse valor fixo para todo documento. |
| `REDATOR_API_TTL` | `1800` | Vida de um job, em segundos. Renovada a cada acesso da interface a um documento pronto. |
| `REDATOR_API_TTL_MAXIMO` | `7200` | Teto da vida de um job, contado do upload: a renovação nunca passa dele. |
| `REDATOR_MAX_EXPORTACOES` | `1` | Exportações ao mesmo tempo. A próxima espera a vez. |
| `REDATOR_API_MAX_BYTES` | `52428800` | Tamanho máximo do upload (50 MB). |
| `REDATOR_PURGA_SEGUNDOS` | `300` | Intervalo da limpeza de jobs vencidos. |
| `REDATOR_FRONT_DIR` | `frontend\dist` | Onde está o build da interface. |

As pastas padrão ficam no perfil de quem roda o servidor, fora do `%TEMP%`.
Os temporários do OCR (a imagem de cada página e o texto lido dela) também:
ficam na pasta `tmp` de cada job, que sai junto com ele, e em `tmp` dentro da
pasta de jobs, para o OCR da exportação, esvaziada na subida e apagada no
desligamento (Fase 18 do `DECISOES.md`).
Rode o servidor sempre com o mesmo usuário Windows.

Valor inválido em qualquer variável numérica (texto, zero, negativo) faz o
servidor **recusar a subida** com o nome da variável na mensagem; ele nunca
segue com o padrão em silêncio.

#### Velocidade do OCR e memória

Num PDF digitalizado, quase todo o tempo é do Tesseract (Fase 17 do
`DECISOES.md`). Cada documento lê `REDATOR_OCR_PARALELO` páginas ao mesmo
tempo, e o resultado é **idêntico** para qualquer valor: muda só a
velocidade. O padrão divide os núcleos entre os documentos simultâneos (4
núcleos e `REDATOR_MAX_JOBS=2` dão 2 por documento), para que dois
documentos juntos não disputem a CPU.

- **Uma pessoa por vez:** `REDATOR_MAX_JOBS=1` deixa o padrão usar todos os
  núcleos num documento só.
- **Pouca memória:** cada página a mais em paralelo custa, no pico, uma
  imagem de página (~26 MB) mais um processo Tesseract: medido, de 140 a
  190 MB. Um documento com 2 páginas em paralelo chegou a 460–520 MB; com 4,
  a ~790 MB (Fase 17 do `DECISOES.md`). Se a máquina começar a usar disco
  (paginação), baixe `REDATOR_OCR_PARALELO`.
- Mais páginas em paralelo do que núcleos não acelera nada.

Se uma página passar de `REDATOR_OCR_TIMEOUT`, ou o documento passar do tempo
limite, o processamento **falha com a mensagem do motivo** — nenhuma página é
pulada. Para documentos muito grandes, divida o PDF.

A exportação (Fase 20) roda num processo próprio, com o mesmo tempo limite
do documento, e reaproveita o texto lido no upload: o único OCR dela é o da
verificação do PDF tarjado, com `REDATOR_OCR_PARALELO` páginas ao mesmo
tempo. Ela soma ao pico de memória um documento a mais (as exportações são
`REDATOR_MAX_EXPORTACOES`, 1 por padrão). Se passar do tempo limite, a
interface avisa e o documento continua lá para tentar de novo.

### Liberar a porta só para a sub-rede interna

**Não execute sem conferir a sub-rede com a TI.** Exige PowerShell como
administrador. Troque `10.0.0.0/24` pela sub-rede da FUNSERV:

```powershell
New-NetFirewallRule -DisplayName "redator 8731 (rede interna)" -Direction Inbound -Protocol TCP -LocalPort 8731 -RemoteAddress 10.0.0.0/24 -Action Allow -Profile Domain,Private
```

### Logs

Em `REDATOR_LOG_DIR\redator.log` (5 MB por arquivo, 10 arquivos guardados):
cada requisição (data/hora, IP, método, rota, status), logins recusados,
uploads, exportações, reprovações da verificação, limpezas e todo erro
`CRITICAL`. Um `CRITICAL` de limpeza significa **dado pessoal retido em
disco**: alguém precisa olhar a pasta de jobs.

O log **nunca** registra conteúdo de documento, nome de arquivo enviado,
valor detectado, senha nem o `job_id` completo (só os 8 primeiros
caracteres). O arquivo é UTF-8; no PowerShell 5.1, leia com:

```powershell
Get-Content "$env:LOCALAPPDATA\redator\logs\redator.log" -Encoding UTF8 -Tail 50
```

### Teste de ponta a ponta à mão

Com o servidor de pé. Com login ativo, acrescente `-u redator` (o curl pede
a senha, que assim não fica no histórico):

```powershell
# POST — devolve 202 e o id, sem esperar o processamento
curl.exe -s -X POST -F "arquivo=@documento-ficticio.pdf" http://127.0.0.1:8731/api/documentos

# GET — repita até status virar "pronto"
curl.exe -s http://127.0.0.1:8731/api/documentos/<job_id>

# DELETE — 204, e o diretório do job some do disco
curl.exe -s -X DELETE http://127.0.0.1:8731/api/documentos/<job_id>
```

Use só PDFs com dados fictícios para testar.

### Um CPF visível não foi detectado

`tools/diagnosticar_pdf.py` mostra, sem imprimir nenhum dado, o que o
sistema viu em cada trecho que parece CPF: a forma (`###.###.###-##`), o
código Unicode de cada separador, se o DV de CPF e o de PIS fecham e o que
foi detectado ali. Ele nunca imprime dígito, texto ao redor nem o nome do
arquivo:

```powershell
uv run python tools/diagnosticar_pdf.py caminho\do\documento.pdf
uv run python tools/diagnosticar_pdf.py caminho\do\documento.pdf --tamanhos 10,11,12
```

Separador invisível (`{U+200B}`) ou DV que não fecha sem rótulo de CPF ao
lado são casos que o detector não cobre (Fase 13 do `DECISOES.md`). O número
partido em duas linhas (`{U+000A}`) passou a ser detectado na Fase 21: com
rótulo de CPF em qualquer forma, e sem rótulo quando a quebra vem logo
depois de um separador de `###.###.###-##`. Sai para revisão, com a tarja
parcial de sempre.

## Desenvolvimento da interface

O servidor do Vite repassa `/api` para a API em `127.0.0.1:8731`
(`frontend/vite.config.ts`):

```powershell
uv run redator-serve        # terminal 1: a API
cd frontend; npm run dev    # terminal 2: http://127.0.0.1:5173
```

## Uso básico

```python
from redator.detectors import TODOS_DETECTORES
from redator.pdf import process_pdf, gerar_pdf_debug
from redator.ocr import extract_pdf_scanned

# PDF com camada de texto
entidades = process_pdf("documento.pdf", list(TODOS_DETECTORES))

# PDF digitalizado: mesmo pipeline, extrator diferente
entidades = process_pdf(
    "digitalizado.pdf", list(TODOS_DETECTORES), extrator=extract_pdf_scanned
)

# PDF de inspeção visual, com cada entidade marcada em vermelho
gerar_pdf_debug(
    "digitalizado.pdf", "debug.pdf", entidades, extrator=extract_pdf_scanned
)
```

`process_pdf` devolve `dict[página -> list[Entity]]`, com offsets no texto
extraído daquela página. Passe o **mesmo** `extrator` a `gerar_pdf_debug`: os
offsets só fazem sentido no texto que aquele extrator produziu.

## Layout

```
src/redator/
  entities.py, overlap.py, anchors.py, normalize.py, pipeline.py   # Fase 1: deteccao em texto
  validators.py, detectors/                                         # DV e detectores
  pdf/        extract.py (texto + bbox por caractere), pipeline.py (por pagina, debug)
  ocr/        base.py (Protocol OcrEngine), tesseract_engine.py, scanned.py
  perfil.py, redacao.py, verificacao.py                             # politica, redacao real, conferencia
  troca.py                                                          # troca de tipo pelo revisor
  api/        app.py (rotas, login, estaticos), executor.py (processo por job),
              servidor.py (redator-serve), jobs.py, storage.py, acesso.py,
              registro.py (log), instancia.py (trava), config.py, schemas.py
frontend/     interface de revisao (React + Vite); o build vai para frontend/dist
iniciar.ps1   sobe o servidor no Windows
tools/        diagnosticar_pdf.py (por que um CPF nao foi detectado, sem imprimir dado)
tests/
  fixtures/textos/     corpus anotado (golden set)
  fixtures/pdf/        gerador de PDFs sinteticos (nenhum binario versionado)
  fixtures/pdf_manual/ PDFs reais de teste — fora do git
```
