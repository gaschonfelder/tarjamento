/**
 * A tela de revisão: PDF renderizado, tarjas por cima, painel e finalização.
 *
 * O PDF vem do `File` que o usuário escolheu, que já está no browser — não é
 * pedido de volta à API. Além de poupar um download, isso mantém o PDF fora
 * da rede: a API já devolve os valores detectados, não precisa devolver o
 * documento inteiro também.
 */
import { useEffect, useMemo, useReducer, useState } from 'react';
import {
  getDocument,
  GlobalWorkerOptions,
  type PDFDocumentLoadingTask,
  type PDFDocumentProxy,
} from 'pdfjs-dist';
import trabalhadorUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url';
import {
  ErroApi,
  ExportacaoIncompleta,
  VerificacaoReprovada,
  exportarDocumento,
  listarAnotacoes,
} from '../api/client';
import type {
  AnotacaoResponse,
  BBox,
  EntidadeFaltando,
  JobResponse,
  VazamentoVerificacao,
} from '../types';
import ListaVazamentos from './ListaVazamentos';
import Navegador from './Navegador';
import {
  conflitosDeAnotacao,
  ESTADO_INICIAL,
  FILTRO_TODOS,
  itensDaNavegacao,
  montarDecisoes,
  nomeDaAnotacao,
  nomeDoTipo,
  plural,
  porTipo,
  reduzir,
  resumir,
  TIPO_CPF_MASCARADO,
  TIPOS_SUGESTAO,
  TIPO_MANUAL,
  tipoCorrigido,
  vizinho,
  type FiltroNavegacao,
  type Modo,
  type Tarja,
} from '../state/revisao';

/** "Não tarjar todos" de um tipo, à espera de confirmação. */
interface GrupoAConfirmar {
  type: string;
  /** Quantas estão tarjadas hoje e vão ficar legíveis. */
  quantas: number;
  /** Dessas, quantas estão sinalizadas para revisão e nunca foram abertas. */
  naoAbertas: number;
}
import PaginaPdf from './PaginaPdf';
import PainelResumo from './PainelResumo';

GlobalWorkerOptions.workerSrc = trabalhadorUrl;

const ESCALA_MINIMA = 0.5;
const ESCALA_MAXIMA = 3;
/** Largura-alvo da página na tela, em px, para a escala inicial. */
const LARGURA_ALVO = 820;

interface Props {
  job: JobResponse;
  arquivo: File;
  onDescartar: () => void;
}

/**
 * O foco está num campo que consome teclas (o seletor de tipo, um input):
 * aí o atalho não pode roubar a digitação.
 */
function focoEmCampo(alvo: EventTarget | null): boolean {
  if (!(alvo instanceof HTMLElement)) return false;
  if (alvo.isContentEditable) return true;
  return alvo.tagName === 'INPUT' || alvo.tagName === 'TEXTAREA' || alvo.tagName === 'SELECT';
}

/** `<nome original>_redigido.pdf` — a extensão original, se houver, não dobra. */
function nomeExportado(nomeOriginal: string): string {
  const semExtensao = nomeOriginal.replace(/\.pdf$/i, '') || 'documento';
  return `${semExtensao}_redigido.pdf`;
}

/**
 * Dispara o download de um blob no browser, sem navegar a página.
 *
 * O sandbox de artefatos bloqueia isso, mas esta é a aplicação real rodando
 * no navegador do usuário, não um artefato — o padrão `<a download>` + URL de
 * objeto é o jeito correto aqui.
 */
function baixar(blob: Blob, nomeArquivo: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = nomeArquivo;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

export default function RevisaoDocumento({ job, arquivo, onDescartar }: Props) {
  const paginas = useMemo(() => job.paginas ?? [], [job.paginas]);

  const [estado, despachar] = useReducer(reduzir, ESTADO_INICIAL);
  const [documento, setDocumento] = useState<PDFDocumentProxy | null>(null);
  const [erroPdf, setErroPdf] = useState<string | null>(null);
  const [escala, setEscala] = useState(() => {
    const primeira = paginas[0];
    if (!primeira) return 1;
    return Math.min(ESCALA_MAXIMA, Math.max(ESCALA_MINIMA, LARGURA_ALVO / primeira.largura));
  });
  const [resumoAberto, setResumoAberto] = useState(false);
  const [exportando, setExportando] = useState(false);
  const [erroExportacao, setErroExportacao] = useState<string | null>(null);
  const [faltandoRevisao, setFaltandoRevisao] = useState<EntidadeFaltando[] | null>(null);
  // O que a última verificação reprovou, e onde. Fica na tela (contornado na
  // página e listado no topo) até a próxima tentativa de exportar.
  const [vazamentos, setVazamentos] = useState<VazamentoVerificacao[]>([]);
  const [vazamentoFocado, setVazamentoFocado] = useState<number | null>(null);
  // Conta os cliques em "Ver na página": rever o mesmo achado rola de novo.
  const [pedidosDeVer, setPedidosDeVer] = useState(0);
  const [grupoAConfirmar, setGrupoAConfirmar] = useState<GrupoAConfirmar | null>(null);
  // Fase 19: carimbos e destaques do original, e os que o revisor mandou
  // tirar. Como o resto da revisão, a escolha só existe nesta tela.
  const [anotacoes, setAnotacoes] = useState<AnotacaoResponse[]>([]);
  const [anotacoesRemovidas, setAnotacoesRemovidas] = useState<ReadonlySet<string>>(
    () => new Set(),
  );
  const [erroAnotacoes, setErroAnotacoes] = useState<string | null>(null);
  // Fase 21: o filtro da barra de navegação item a item.
  const [filtro, setFiltro] = useState<FiltroNavegacao>(FILTRO_TODOS);
  // A revisão como estava quando a verificação reprovou. Exportar de novo
  // sem mudar nada reprova de novo, então o Confirmar fica travado até o
  // revisor mexer em alguma tarja ou anotação.
  const [reprovadaEm, setReprovadaEm] = useState<string | null>(null);

  // As tarjas nascem das páginas da API, uma vez.
  useEffect(() => {
    despachar({ tipo: 'carregar', paginas });
  }, [paginas]);

  // As anotações visuais do original, uma vez por job.
  useEffect(() => {
    const controle = new AbortController();
    listarAnotacoes(job.id, controle.signal)
      .then((lista) => {
        setAnotacoes(lista);
        setErroAnotacoes(null);
      })
      .catch((e: unknown) => {
        if (controle.signal.aborted) return;
        setErroAnotacoes(e instanceof Error ? e.message : 'falha ao listar as anotações');
      });
    return () => controle.abort();
  }, [job.id]);

  // O documento PDF.js, a partir do arquivo local. Quem se destrói é a
  // TAREFA de carregamento (ela é a dona do worker), não o documento.
  useEffect(() => {
    let cancelado = false;
    let tarefa: PDFDocumentLoadingTask | null = null;

    void (async () => {
      try {
        const dados = await arquivo.arrayBuffer();
        if (cancelado) return;
        // Sem `wasmUrl` o PDF.js não decodifica CCITT Fax, JBIG2 nem JPEG 2000,
        // e a página digitalizada sai em branco. Servido da própria origem.
        tarefa = getDocument({
          data: new Uint8Array(dados),
          wasmUrl: `${import.meta.env.BASE_URL}pdfjs-wasm/`,
        });
        const aberto = await tarefa.promise;
        if (cancelado) return;
        setDocumento(aberto);
      } catch (e) {
        if (!cancelado) setErroPdf(e instanceof Error ? e.message : 'falha ao abrir o PDF');
      }
    })();

    return () => {
      cancelado = true;
      void tarefa?.destroy();
    };
  }, [arquivo]);

  // "Ver na página" leva até o achado: a caixa dele, ou a página sem caixa.
  useEffect(() => {
    if (vazamentoFocado === null) return;
    const v = vazamentos[vazamentoFocado];
    if (!v || v.pagina === null) return;
    const alvo =
      document.getElementById(`vazamento-${vazamentoFocado}`) ??
      document.getElementById(`pagina-${v.pagina}`);
    alvo?.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }, [vazamentoFocado, vazamentos, pedidosDeVer]);

  function verVazamento(indice: number) {
    setResumoAberto(false);
    setVazamentoFocado(indice);
    setPedidosDeVer((n) => n + 1);
  }

  // Selecionar pelo painel leva a página até a tarja.
  useEffect(() => {
    if (!estado.selecionada) return;
    const alvo = document.getElementById(`tarja-${estado.selecionada}`);
    alvo?.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }, [estado.selecionada]);

  const modalAberto = resumoAberto || grupoAConfirmar !== null;

  const itens = useMemo(() => itensDaNavegacao(estado.tarjas, filtro), [estado.tarjas, filtro]);

  /** Leva a tela até a tarja: seleciona (o efeito acima rola) e conta como vista. */
  function irPara(tarja: Tarja | null) {
    if (!tarja) return;
    despachar({ tipo: 'selecionar', id: tarja.id });
    despachar({ tipo: 'marcarVista', id: tarja.id });
  }

  function navegar(passo: 1 | -1) {
    irPara(vizinho(itens, estado.selecionada, passo));
  }

  // Atalhos: T entra no modo de tarja manual, Esc sai dele (a mesma ação
  // `definirModo` do botão da barra). Fase 21: ↑/↓, ←/→ ou P/N andam item a
  // item, como o "Localizar" do Word; Espaço tarja ou solta o item atual.
  useEffect(() => {
    function aoTeclar(evento: KeyboardEvent) {
      if (evento.ctrlKey || evento.altKey || evento.metaKey) return;
      if (focoEmCampo(evento.target)) return;
      // O autopreenchimento do Chrome dispara keydown sem `key`.
      const tecla = typeof evento.key === 'string' ? evento.key.toLowerCase() : '';

      if (!modalAberto) {
        if (tecla === 'arrowdown' || tecla === 'arrowright' || tecla === 'n') {
          evento.preventDefault();
          navegar(1);
          return;
        }
        if (tecla === 'arrowup' || tecla === 'arrowleft' || tecla === 'p') {
          evento.preventDefault();
          navegar(-1);
          return;
        }
        if (tecla === ' ') {
          // Num botão com foco, o Espaço é dele (aperta o botão).
          if (evento.target instanceof HTMLButtonElement) return;
          const atual = estado.tarjas.find((t) => t.id === estado.selecionada);
          if (!atual || atual.type === TIPO_CPF_MASCARADO) return;
          evento.preventDefault();
          if (!evento.repeat) despachar({ tipo: 'alternarRejeicao', id: atual.id });
          return;
        }
      }
      if (evento.repeat) return;

      if (tecla === 't') {
        // Já desenhando: nada a fazer (despachar de novo limparia a seleção).
        // Com um modal aberto, o modo mudaria escondido atrás dele.
        if (estado.modo === 'desenhar' || modalAberto) return;
        evento.preventDefault();
        despachar({ tipo: 'definirModo', modo: 'desenhar' });
      } else if (tecla === 'escape') {
        if (estado.modo !== 'desenhar') return;
        despachar({ tipo: 'definirModo', modo: 'navegar' });
      }
    }
    window.addEventListener('keydown', aoTeclar);
    return () => window.removeEventListener('keydown', aoTeclar);
  });

  const resumo = useMemo(() => resumir(estado.tarjas), [estado.tarjas]);
  const conflitos = useMemo(
    () => conflitosDeAnotacao(anotacoes, estado.tarjas),
    [anotacoes, estado.tarjas],
  );
  // Só sai o que está em conflito AGORA e foi marcado: se a tarja mudou de
  // lugar e a anotação deixou de encostar nela, a marca antiga não vira uma
  // remoção que a tela não mostra mais.
  const conflitosPendentes = conflitos.filter((c) => !anotacoesRemovidas.has(c.chave));
  const remocoes = conflitos
    .filter((c) => anotacoesRemovidas.has(c.chave))
    .map((c) => ({ pagina: c.anotacao.pagina, indice: c.anotacao.indice }));

  // O que vai ao servidor, numa string: muda só quando muda alguma decisão
  // (olhar uma tarja não muda nada).
  const assinaturaDaRevisao = JSON.stringify([montarDecisoes(estado.tarjas), remocoes]);
  const repeteAReprovada = reprovadaEm !== null && reprovadaEm === assinaturaDaRevisao;

  function alternarRemocao(chave: string) {
    setAnotacoesRemovidas((atual) => {
      const nova = new Set(atual);
      if (nova.has(chave)) nova.delete(chave);
      else nova.add(chave);
      return nova;
    });
  }

  /**
   * "Tarjar todos" vai direto. "Não tarjar todos" deixa dado legível no PDF
   * final e passa antes por confirmação, com quantos valores ficam visíveis
   * e quantos deles ninguém abriu.
   */
  function definirTipo(type: string, tarjar: boolean) {
    if (tarjar) {
      despachar({ tipo: 'definirTarjaDoTipo', type, tarjar: true });
      return;
    }
    const afetadas = estado.tarjas.filter(
      (t) => t.origem === 'api' && t.type === type && !t.rejeitada,
    );
    if (afetadas.length === 0) return;
    setGrupoAConfirmar({
      type,
      quantas: afetadas.length,
      naoAbertas: afetadas.filter((t) => t.requiresReview && !t.vista).length,
    });
  }

  function ajustarZoom(nova: number) {
    setEscala(Math.min(ESCALA_MAXIMA, Math.max(ESCALA_MINIMA, Number(nova.toFixed(2)))));
  }

  async function confirmar() {
    setExportando(true);
    setErroExportacao(null);
    setFaltandoRevisao(null);
    setVazamentos([]);
    setVazamentoFocado(null);
    setReprovadaEm(null);
    try {
      const blob = await exportarDocumento(job.id, montarDecisoes(estado.tarjas), remocoes);
      baixar(blob, nomeExportado(arquivo.name));
      // O job já foi destruído no servidor ao servir o download: só resta
      // limpar o estado local e voltar para a tela de upload.
      setResumoAberto(false);
      onDescartar();
    } catch (e) {
      if (e instanceof ExportacaoIncompleta) {
        setFaltandoRevisao(e.faltando);
      } else if (e instanceof VerificacaoReprovada) {
        setErroExportacao(e.message);
        setVazamentos(e.vazamentos);
        setReprovadaEm(assinaturaDaRevisao);
      } else {
        setErroExportacao(
          e instanceof ErroApi ? e.message : 'Não consegui falar com a API para exportar.',
        );
      }
    } finally {
      setExportando(false);
    }
  }

  if (erroPdf) {
    return (
      <div className="aviso aviso--erro">
        <p>Não consegui abrir este PDF no navegador: {erroPdf}</p>
        <button type="button" className="botao" onClick={onDescartar}>
          Voltar
        </button>
      </div>
    );
  }

  const modoAtual: Modo = estado.modo;
  const visiveis = resumo.rejeitadas + resumo.publicadasPeloPerfil;
  const bloqueada = conflitosPendentes.length > 0 || repeteAReprovada;

  /** Fecha o modal e leva até a tarja manual que a anotação toca. */
  function verConflito(idDaTarja: string | undefined) {
    setResumoAberto(false);
    irPara(estado.tarjas.find((t) => t.id === idDaTarja) ?? null);
  }

  return (
    <div className="revisao">
      <div className="revisao__centro">
        <header className="revisao__barra">
          <span className="revisao__titulo">
            Revisão · {plural(paginas.length, 'página', 'páginas')}
          </span>
          <span className="revisao__zoom">
            <button
              type="button"
              className="botao botao--pequeno"
              onClick={() => ajustarZoom(escala - 0.25)}
              aria-label="Diminuir o zoom"
            >
              −
            </button>
            <span className="revisao__escala">{Math.round(escala * 100)}%</span>
            <button
              type="button"
              className="botao botao--pequeno"
              onClick={() => ajustarZoom(escala + 0.25)}
              aria-label="Aumentar o zoom"
            >
              +
            </button>
          </span>
          <button
            type="button"
            className={`botao ${modoAtual === 'desenhar' ? 'botao--ativo' : ''}`}
            onClick={() =>
              despachar({
                tipo: 'definirModo',
                modo: modoAtual === 'desenhar' ? 'navegar' : 'desenhar',
              })
            }
            title={
              modoAtual === 'desenhar'
                ? 'Cancelar a marcação (atalho: Esc)'
                : 'Desenhar uma tarja sobre a página (atalho: T)'
            }
            aria-keyshortcuts={modoAtual === 'desenhar' ? 'Escape' : 'T'}
          >
            {modoAtual === 'desenhar' ? 'Cancelar marcação (Esc)' : 'Tarja manual (T)'}
          </button>
          <button
            type="button"
            className="botao botao--primario"
            onClick={() => setResumoAberto(true)}
          >
            Finalizar revisão
          </button>
        </header>

        {modoAtual === 'desenhar' && (
          <p className="revisao__dica-desenho">
            Clique e arraste sobre a página para marcar a área. Esc cancela.
          </p>
        )}

        <div className="revisao__alertas">
          {vazamentos.length > 0 && !resumoAberto && (
            <div className="alerta alerta--erro" role="alert">
              <p className="alerta__titulo">
                A última exportação foi reprovada: a verificação achou{' '}
                {plural(vazamentos.length, 'problema', 'problemas')}
              </p>
              <ListaVazamentos vazamentos={vazamentos} onVer={verVazamento} />
            </div>
          )}

          {erroAnotacoes && (
            <div className="alerta alerta--erro">
              <p className="alerta__titulo">Não consegui listar as anotações do documento</p>
              <p>
                {erroAnotacoes}. Um carimbo ou marca-texto por cima de uma tarja manual pode
                reprovar a exportação.
              </p>
            </div>
          )}

          {conflitos.map((c) => {
            const removida = anotacoesRemovidas.has(c.chave);
            const nome = nomeDaAnotacao(c.anotacao.subtipo);
            return (
              <div
                key={c.chave}
                className={`alerta ${removida ? 'alerta--resolvido' : 'alerta--atencao'}`}
              >
                <div className="alerta__texto">
                  <p className="alerta__titulo">
                    {nome} encosta numa tarja manual (página {c.anotacao.pagina + 1})
                  </p>
                  <p>
                    {removida
                      ? 'Sai do PDF na exportação, como você pediu.'
                      : 'Enquanto ficar, a exportação vai ser reprovada. Nada é removido sem o seu clique.'}
                  </p>
                </div>
                <div className="alerta__acoes">
                  <button
                    type="button"
                    className="botao botao--pequeno botao--discreto"
                    onClick={() => verConflito(c.tarjas[0])}
                  >
                    Ver na página
                  </button>
                  <button
                    type="button"
                    className={`botao botao--pequeno ${removida ? '' : 'botao--primario'}`}
                    onClick={() => alternarRemocao(c.chave)}
                  >
                    {removida ? 'Manter no PDF' : 'Remover do PDF'}
                  </button>
                </div>
              </div>
            );
          })}
        </div>

        {estado.tarjas.length > 0 && (
          <Navegador
            tarjas={estado.tarjas}
            itens={itens}
            selecionada={estado.selecionada}
            filtro={filtro}
            onFiltro={setFiltro}
            onAnterior={() => navegar(-1)}
            onProximo={() => navegar(1)}
            onAlternar={(id) => despachar({ tipo: 'alternarRejeicao', id })}
          />
        )}

        <main className="revisao__paginas">
          {!documento && <p className="revisao__carregando">Abrindo o documento…</p>}

          {documento &&
            paginas.map((pagina) => (
              <PaginaPdf
                key={pagina.numero}
                documento={documento}
                pagina={pagina}
                tarjas={estado.tarjas.filter((t) => t.pagina === pagina.numero)}
                conflitos={conflitos.filter((c) => c.anotacao.pagina === pagina.numero)}
                anotacoesRemovidas={anotacoesRemovidas}
                vazamentos={vazamentos.flatMap((v, indice) =>
                  v.pagina === pagina.numero
                    ? [{ indice, caixas: v.caixas, focado: indice === vazamentoFocado }]
                    : [],
                )}
                escala={escala}
                modo={modoAtual}
                selecionada={estado.selecionada}
                onVista={(id) => despachar({ tipo: 'marcarVista', id })}
                onSelecionar={(id) => despachar({ tipo: 'selecionar', id })}
                onAlternarRejeicao={(id) => despachar({ tipo: 'alternarRejeicao', id })}
                onRemoverManual={(id) => despachar({ tipo: 'removerManual', id })}
                onAjustar={(id, indice, bbox: BBox) =>
                  despachar({ tipo: 'ajustarBBox', id, indice, bbox })
                }
                onTrocarTipo={(id, type) => despachar({ tipo: 'trocarTipo', id, type })}
                onDesenhar={(numero, bbox) =>
                  despachar({ tipo: 'adicionarManual', pagina: numero, bbox })
                }
              />
            ))}
        </main>
      </div>

      <PainelResumo
        resumo={resumo}
        tarjas={estado.tarjas}
        filtro={filtro}
        onFiltro={setFiltro}
        onDefinirTipo={definirTipo}
        onDescartar={onDescartar}
      />

      {resumoAberto && (
        <div className="modal" role="dialog" aria-modal="true" aria-labelledby="titulo-resumo">
          <div className="modal__caixa modal__caixa--larga">
            <h2 id="titulo-resumo">Finalizar revisão</h2>

            <dl className="modal__placar">
              <div>
                <dd>{resumo.ativas}</dd>
                <dt>vão ser tarjadas</dt>
              </div>
              <div>
                <dd>{visiveis}</dd>
                <dt>ficam visíveis</dt>
              </div>
              {resumo.manuais > 0 ? (
                <div>
                  <dd>{resumo.manuais}</dd>
                  <dt>{resumo.manuais === 1 ? 'tarja manual' : 'tarjas manuais'}</dt>
                </div>
              ) : (
                <div className={resumo.pendentes > 0 ? 'modal__placar--alerta' : ''}>
                  <dd>{resumo.pendentes}</dd>
                  <dt>falta conferir</dt>
                </div>
              )}
            </dl>

            <table className="modal__tabela">
              <thead>
                <tr>
                  <th>Tipo</th>
                  <th>Tarjados</th>
                  <th>Visíveis</th>
                </tr>
              </thead>
              <tbody>
                {porTipo(estado.tarjas).map((g) => (
                  <tr key={g.type} className={g.naoTarjadas > 0 ? 'modal__linha--visivel' : ''}>
                    <td>
                      {nomeDoTipo(g.type)}
                      {TIPOS_SUGESTAO.includes(g.type) && ' (sugestão)'}
                      {g.type === TIPO_CPF_MASCARADO && ' (nunca tarjado no PDF)'}
                    </td>
                    <td>{g.tarjadas}</td>
                    <td>{g.type === TIPO_MANUAL && g.naoTarjadas === 0 ? '—' : g.naoTarjadas}</td>
                  </tr>
                ))}
              </tbody>
            </table>

            {resumo.corrigidas > 0 && (
              <p className="modal__nota">
                Tipo corrigido:{' '}
                {estado.tarjas
                  .filter((t) => !t.rejeitada && tipoCorrigido(t))
                  .map((t) => `${nomeDoTipo(t.tipoOriginal)} → ${nomeDoTipo(t.type)}`)
                  .join(', ')}
                .
              </p>
            )}

            {resumo.pendentes > 0 ? (
              <div className="aviso aviso--atencao">
                <p>
                  {resumo.pendentes === 1
                    ? '1 tarja sinalizada para revisão ainda não foi aberta.'
                    : `${resumo.pendentes} tarjas sinalizadas para revisão ainda não foram abertas.`}{' '}
                  São as que o detector considera frágeis: vale olhar antes de confirmar (filtro
                  &quot;Para conferir&quot;).
                </p>
              </div>
            ) : (
              <p className="modal__ok">Todas as tarjas sinalizadas foram conferidas.</p>
            )}

            {remocoes.length > 0 && (
              <p className="modal__nota">
                Vão sair do PDF, como você pediu:{' '}
                {conflitos
                  .filter((c) => anotacoesRemovidas.has(c.chave))
                  .map((c) => `${nomeDaAnotacao(c.anotacao.subtipo)} (p. ${c.anotacao.pagina + 1})`)
                  .join(', ')}
                .
              </p>
            )}

            {(conflitosPendentes.length > 0 || erroExportacao || faltandoRevisao) && (
              <div className="alerta alerta--erro modal__bloqueio" role="alert">
                {erroExportacao && (
                  <>
                    <p className="alerta__titulo">
                      {vazamentos.length > 0
                        ? 'A exportação foi reprovada: não publique este arquivo'
                        : 'A exportação falhou: não publique este arquivo'}
                    </p>
                    <p>
                      {vazamentos.length > 0
                        ? `A verificação achou ${plural(vazamentos.length, 'problema', 'problemas')}. Corrija e exporte de novo.`
                        : erroExportacao}
                    </p>
                    <ListaVazamentos vazamentos={vazamentos} onVer={verVazamento} />
                  </>
                )}

                {conflitosPendentes.length > 0 && (
                  <>
                    <p className="alerta__titulo">
                      A exportação vai ser reprovada:{' '}
                      {conflitosPendentes.length === 1
                        ? 'uma anotação encosta em tarja manual'
                        : `${conflitosPendentes.length} anotações encostam em tarja manual`}
                    </p>
                    <ul className="vazamentos">
                      {conflitosPendentes.map((c) => (
                        <li key={c.chave} className="vazamentos__item">
                          <span className="vazamentos__onde">
                            {nomeDaAnotacao(c.anotacao.subtipo)} · página {c.anotacao.pagina + 1}
                          </span>
                          <button
                            type="button"
                            className="botao botao--link"
                            onClick={() => verConflito(c.tarjas[0])}
                          >
                            Ver na página
                          </button>
                        </li>
                      ))}
                    </ul>
                    <p className="vazamentos__dica">
                      Volte e use &quot;Remover do PDF&quot; no aviso do topo, ou ajuste a tarja.
                    </p>
                  </>
                )}

                {faltandoRevisao && (
                  <>
                    <p className="alerta__titulo">
                      O servidor recusou: faltou decisão para{' '}
                      {plural(faltandoRevisao.length, 'tarja', 'tarjas')}
                    </p>
                    <p>Nada foi perdido: a revisão continua como estava.</p>
                    <ul className="vazamentos">
                      {faltandoRevisao.map((f) => (
                        <li key={f.entidade_id} className="vazamentos__item">
                          {nomeDoTipo(f.type)} · página {f.pagina + 1}
                        </li>
                      ))}
                    </ul>
                  </>
                )}
              </div>
            )}

            <p className="modal__nota">
              Ao confirmar, o PDF é tarjado no servidor e baixado. O documento some do servidor
              quando o download começa: esta é a única chance de exportar esta revisão.
            </p>

            <div className="modal__acoes">
              {repeteAReprovada && (
                <span className="modal__trava">Corrija algo antes de tentar de novo.</span>
              )}
              <button
                type="button"
                className="botao"
                onClick={() => setResumoAberto(false)}
                disabled={exportando}
              >
                {bloqueada ? 'Voltar e corrigir' : 'Voltar e revisar'}
              </button>
              <button
                type="button"
                className="botao botao--primario"
                onClick={() => void confirmar()}
                disabled={exportando || bloqueada}
              >
                {exportando
                  ? 'Exportando…'
                  : resumo.pendentes > 0
                    ? 'Confirmar mesmo assim'
                    : 'Confirmar e baixar'}
              </button>
            </div>
          </div>
        </div>
      )}

      {grupoAConfirmar && (
        <div className="modal" role="dialog" aria-modal="true" aria-labelledby="titulo-grupo">
          <div className="modal__caixa">
            <h2 id="titulo-grupo">Não tarjar nenhum {nomeDoTipo(grupoAConfirmar.type)}?</h2>
            <div className="aviso aviso--atencao">
              <p>
                {grupoAConfirmar.quantas === 1 ? (
                  <>
                    1 valor de {nomeDoTipo(grupoAConfirmar.type)} vai ficar <strong>legível</strong>
                  </>
                ) : (
                  <>
                    {grupoAConfirmar.quantas} valores de {nomeDoTipo(grupoAConfirmar.type)} vão
                    ficar <strong>legíveis</strong>
                  </>
                )}{' '}
                no PDF final.
                {grupoAConfirmar.naoAbertas > 0 && (
                  <>
                    {' '}
                    {grupoAConfirmar.naoAbertas === 1
                      ? '1 deles está sinalizado para revisão e você ainda não abriu.'
                      : `${grupoAConfirmar.naoAbertas} deles estão sinalizados para revisão e você ainda não abriu.`}
                  </>
                )}
              </p>
            </div>
            <div className="modal__acoes">
              <button type="button" className="botao" onClick={() => setGrupoAConfirmar(null)}>
                Cancelar
              </button>
              <button
                type="button"
                className="botao botao--primario"
                onClick={() => {
                  despachar({
                    tipo: 'definirTarjaDoTipo',
                    type: grupoAConfirmar.type,
                    tarjar: false,
                  });
                  setGrupoAConfirmar(null);
                }}
              >
                Deixar visíveis
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
