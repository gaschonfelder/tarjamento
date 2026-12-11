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
import {
  conflitosDeAnotacao,
  ESTADO_INICIAL,
  montarDecisoes,
  nomeDaAnotacao,
  porTipo,
  reduzir,
  resumir,
  TIPO_CPF_MASCARADO,
  tipoCorrigido,
  type Modo,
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

  // Atalhos: T entra no modo de tarja manual, Esc sai dele. Usam a mesma
  // ação `definirModo` do botão do painel — não há segundo caminho.
  useEffect(() => {
    function aoTeclar(evento: KeyboardEvent) {
      if (evento.ctrlKey || evento.altKey || evento.metaKey || evento.repeat) return;
      if (focoEmCampo(evento.target)) return;
      // O autopreenchimento do Chrome dispara keydown sem `key`.
      const tecla = typeof evento.key === 'string' ? evento.key.toLowerCase() : '';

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
  }, [estado.modo, modalAberto]);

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

  return (
    <div className="revisao">
      <main className="revisao__paginas">
        {!documento && <p className="revisao__carregando">Abrindo o documento…</p>}

        {vazamentos.length > 0 && !resumoAberto && (
          <div className="aviso aviso--erro revisao__vazamentos" role="alert">
            <p>
              <strong>A última exportação foi reprovada</strong> — a verificação achou{' '}
              {vazamentos.length} problema(s):
            </p>
            <ListaVazamentos vazamentos={vazamentos} onVer={verVazamento} />
          </div>
        )}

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

      <PainelResumo
        resumo={resumo}
        tarjas={estado.tarjas}
        selecionada={estado.selecionada}
        modo={modoAtual}
        escala={escala}
        onSelecionar={(id) => despachar({ tipo: 'selecionar', id })}
        conflitos={conflitos}
        anotacoesRemovidas={anotacoesRemovidas}
        erroAnotacoes={erroAnotacoes}
        onAlternarRemocao={alternarRemocao}
        onDefinirTipo={definirTipo}
        onAlternarModo={() =>
          despachar({ tipo: 'definirModo', modo: modoAtual === 'desenhar' ? 'navegar' : 'desenhar' })
        }
        onZoom={ajustarZoom}
        onFinalizar={() => setResumoAberto(true)}
        onDescartar={onDescartar}
      />

      {resumoAberto && (
        <div className="modal" role="dialog" aria-modal="true" aria-labelledby="titulo-resumo">
          <div className="modal__caixa">
            <h2 id="titulo-resumo">Finalizar revisão</h2>

            <ul className="modal__numeros">
              <li>
                <strong>{resumo.ativas}</strong> tarja(s) serão aplicadas
              </li>
              <li>
                <strong>{resumo.rejeitadas}</strong> rejeitada(s)
              </li>
              {resumo.publicadasPeloPerfil > 0 && (
                <li>
                  <strong>{resumo.publicadasPeloPerfil}</strong> publicada(s) pelo perfil (CNPJ,
                  processo)
                </li>
              )}
              <li>
                <strong>{resumo.sinalizadas}</strong> sinalizada(s) para revisão
              </li>
              {resumo.manuais > 0 && (
                <li>
                  <strong>{resumo.manuais}</strong> marcada(s) à mão
                </li>
              )}
              {resumo.corrigidas > 0 && (
                <li>
                  <strong>{resumo.corrigidas}</strong> com tipo corrigido:{' '}
                  {estado.tarjas
                    .filter((t) => !t.rejeitada && tipoCorrigido(t))
                    .map((t) => `${t.tipoOriginal} → ${t.type}`)
                    .join(', ')}
                </li>
              )}
            </ul>

            <table className="modal__tabela">
              <thead>
                <tr>
                  <th>Tipo</th>
                  <th>Tarjadas</th>
                  <th>Não tarjadas</th>
                </tr>
              </thead>
              <tbody>
                {porTipo(estado.tarjas).map((g) => (
                  <tr key={g.type} className={g.naoTarjadas > 0 ? 'modal__linha--visivel' : ''}>
                    <td>
                      {g.type}
                      {g.type === TIPO_CPF_MASCARADO && ' (nunca tarjado no PDF)'}
                    </td>
                    <td>{g.tarjadas}</td>
                    <td>{g.naoTarjadas}</td>
                  </tr>
                ))}
              </tbody>
            </table>

            {resumo.pendentes > 0 ? (
              <div className="aviso aviso--atencao">
                <p>
                  <strong>{resumo.pendentes}</strong> tarja(s) sinalizadas para revisão ainda não
                  foram abertas. Elas são justamente as que o detector considera frágeis — vale
                  olhar cada uma antes de confirmar.
                </p>
              </div>
            ) : (
              <p className="modal__ok">Todas as tarjas sinalizadas foram revisadas.</p>
            )}

            {remocoes.length > 0 && (
              <p className="modal__nota">
                <strong>{remocoes.length}</strong> anotação(ões) por cima de tarja manual serão
                removidas do PDF, como você pediu:{' '}
                {conflitos
                  .filter((c) => anotacoesRemovidas.has(c.chave))
                  .map((c) => `${nomeDaAnotacao(c.anotacao.subtipo)} (p. ${c.anotacao.pagina + 1})`)
                  .join(', ')}
                .
              </p>
            )}

            {conflitosPendentes.length > 0 && (
              <div className="aviso aviso--erro">
                <p>
                  <strong>{conflitosPendentes.length}</strong> anotação(ões) visual(is) encostam em
                  tarja manual e continuam no PDF:{' '}
                  {conflitosPendentes
                    .map((c) => `${nomeDaAnotacao(c.anotacao.subtipo)} (p. ${c.anotacao.pagina + 1})`)
                    .join(', ')}
                  . A verificação vai <strong>reprovar</strong> a exportação. Volte e use
                  &quot;Remover anotação&quot; no painel, ou ajuste a tarja.
                </p>
              </div>
            )}

            {faltandoRevisao && (
              <div className="aviso aviso--erro">
                <p>
                  O servidor recusou a exportação: faltou decisão para{' '}
                  <strong>{faltandoRevisao.length}</strong> tarja(s) que ele ainda conhece. Nada
                  foi perdido — a revisão continua como estava.
                </p>
                <ul>
                  {faltandoRevisao.map((f) => (
                    <li key={f.entidade_id}>
                      {f.type} · página {f.pagina + 1}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {erroExportacao && (
              <div className="aviso aviso--erro">
                <p>
                  <strong>A exportação falhou — este documento NÃO deve ser considerado seguro.</strong>{' '}
                  {erroExportacao}
                </p>
                <ListaVazamentos vazamentos={vazamentos} onVer={verVazamento} />
              </div>
            )}

            <p className="modal__nota">
              Confirmar redige o documento de verdade no servidor e baixa o PDF pronto. O job é
              destruído no servidor assim que o download começa — esta é a única chance de exportar
              esta revisão.
            </p>

            <div className="modal__acoes">
              <button
                type="button"
                className="botao"
                onClick={() => setResumoAberto(false)}
                disabled={exportando}
              >
                Voltar e revisar
              </button>
              <button
                type="button"
                className="botao botao--primario"
                onClick={() => void confirmar()}
                disabled={exportando}
              >
                {exportando
                  ? 'Exportando…'
                  : resumo.pendentes > 0
                    ? 'Confirmar mesmo assim'
                    : 'Confirmar'}
              </button>
            </div>
          </div>
        </div>
      )}

      {grupoAConfirmar && (
        <div className="modal" role="dialog" aria-modal="true" aria-labelledby="titulo-grupo">
          <div className="modal__caixa">
            <h2 id="titulo-grupo">Não tarjar nenhum {grupoAConfirmar.type}?</h2>
            <div className="aviso aviso--atencao">
              <p>
                <strong>{grupoAConfirmar.quantas}</strong> valor(es) de {grupoAConfirmar.type}{' '}
                ficarão <strong>legíveis</strong> no PDF final.
                {grupoAConfirmar.naoAbertas > 0 && (
                  <>
                    {' '}
                    <strong>{grupoAConfirmar.naoAbertas}</strong> deles estão sinalizados para
                    revisão e você ainda não abriu.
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
