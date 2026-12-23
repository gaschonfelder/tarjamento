/**
 * O estado da revisão: a lista de tarjas e o que o usuário fez com cada uma.
 *
 * Módulo a mais em relação à estrutura pedida, e pela mesma razão de sempre:
 * `RevisaoDocumento.tsx` já cuida de PDF.js, zoom, modos e o modal de
 * finalização; pôr o reducer lá dentro faria dele o arquivo onde tudo mora.
 *
 * A `Tarja` é o modelo de TRABALHO, diferente do `EntidadeResponse` que chega
 * da API: ela carrega o que só existe nesta tela — rejeitada, vista,
 * ajustada, origem — e aceita coisas que a API nunca produz, como uma tarja
 * manual sem confiança e sem texto por trás.
 */
import type {
  AnotacaoResponse,
  BBox,
  DecisaoEntidade,
  EntidadeResponse,
  PaginaResponse,
  TipoAlternativo,
} from '../types';

export type Origem = 'api' | 'manual';

/** Tipo sintético das tarjas que o usuário desenha à mão. */
export const TIPO_MANUAL = 'MANUAL';

export interface Tarja {
  id: string;
  /** O tipo atual: o detectado, ou o que o revisor escolheu na troca. */
  type: string;
  /** O tipo que a API detectou. `type !== tipoOriginal` = tipo corrigido. */
  tipoOriginal: string;
  pagina: number;
  bboxes: BBox[];
  /** A tarja do tipo detectado, para desfazer a troca. */
  bboxesOriginais: BBox[];
  /**
   * O campo inteiro, só para a tela (`bbox_campo` da API). Vazio em tarja
   * manual e num backend anterior ao campo — aí a tela usa `bboxes`.
   */
  campo: BBox[];
  /** O campo do tipo detectado, para desfazer a troca. */
  campoOriginal: BBox[];
  /** Trocas de tipo permitidas pelo servidor, cada uma com a sua tarja. */
  alternativas: TipoAlternativo[];
  /** `null` em tarja manual: o front não detectou nada, o usuário apontou. */
  confidence: number | null;
  context: string | null;
  requiresReview: boolean;
  validated: boolean;
  /**
   * `null` em tarja manual — e isso não é um buraco a preencher: o front só
   * teve acesso à ÁREA marcada, nunca ao texto por baixo dela. Quem tem o
   * texto é o backend, e ele não foi consultado sobre esse retângulo.
   */
  textoOriginal: string | null;
  origem: Origem;
  /**
   * O perfil sugere publicar (CNPJ, processo): nasce rejeitada, e fica no
   * grupo "Publicados pelo perfil" do painel. Quem revisa pode tarjá-la.
   */
  publicadaPeloPerfil: boolean;
  rejeitada: boolean;
  /** O usuário já olhou esta tarja (hover ou clique). Alimenta o aviso final. */
  vista: boolean;
  /** Alguma bbox foi redimensionada à mão. */
  ajustada: boolean;
}

/**
 * Como a tarja é pintada. A ordem das regras é a da especificação:
 * CPF_MASCARADO tem sinal próprio (é sempre `requiresReview`, mas por um
 * motivo bem mais específico que os outros — ver `aparenciaDe`), depois o
 * tipo corrigido pelo revisor, depois `requires_review` ganha de tudo mais,
 * independente da confiança.
 */
export type Aparencia =
  | 'padrao'
  | 'sem_contexto'
  | 'revisao'
  | 'manual'
  | 'mascarado'
  | 'corrigida';

/** O tipo foi trocado pelo revisor (só acontece em tarja da API). */
export function tipoCorrigido(tarja: Tarja): boolean {
  return tarja.type !== tarja.tipoOriginal;
}

function mesmasCaixas(a: BBox[], b: BBox[]): boolean {
  return a.length === b.length && a.every((caixa, i) => caixa.every((v, j) => v === b[i]?.[j]));
}

/**
 * A tarja cobre só parte do campo — hoje, só o CPF validado em PDF nativo
 * (`***.456.789-**`). A tela desenha então o contorno do campo inteiro e o
 * preenchimento só nas `bboxes`, que são o que sai tarjado.
 */
export function tarjaParcial(tarja: Tarja): boolean {
  return tarja.campo.length > 0 && !mesmasCaixas(tarja.campo, tarja.bboxes);
}

export const CONFIANCA_ALTA = 0.9;

/** O tipo sintético que a API usa para um CPF já mascarado no original. */
export const TIPO_CPF_MASCARADO = 'CPF_MASCARADO';

/**
 * Se "Tarjar todos" / "Não tarjar todos" vale para o tipo. Fica de fora a
 * tarja manual (não tem tipo detectado) e o CPF_MASCARADO, que a redação
 * nunca tarja — a ação em grupo não teria efeito no PDF.
 */
export function aceitaAcaoEmGrupo(type: string): boolean {
  return type !== TIPO_MANUAL && type !== TIPO_CPF_MASCARADO;
}

export function aparenciaDe(tarja: Tarja): Aparencia {
  if (tarja.type === TIPO_CPF_MASCARADO) {
    // Checado ANTES de requiresReview: toda tarja deste tipo já chega
    // marcada para revisão (ver redator.detectors.contato), mas o motivo é
    // específico — o valor já veio parcialmente oculto no documento — e
    // merece um sinal diferente do "revisão" genérico (tipo frágil, baixa
    // confiança etc.), não o mesmo amarelo por trás do qual essa distinção
    // se perderia.
    return 'mascarado';
  }
  // Antes de requiresReview: a troca já é a decisão de quem revisou, e o
  // sinal precisa mostrar que a tarja não é mais a que o detector propôs.
  if (tipoCorrigido(tarja)) return 'corrigida';
  if (tarja.requiresReview) return 'revisao';
  if (tarja.origem === 'manual') return 'manual';
  if (tarja.confidence !== null && tarja.confidence >= CONFIANCA_ALTA && tarja.context === null) {
    // Achado por validador (dígito verificador), sem âncora textual por
    // perto — o CPF em bloco de assinatura é o caso típico. Confiável, mas
    // sem nada no texto que confirme o que ele é.
    return 'sem_contexto';
  }
  return 'padrao';
}

export type Modo = 'navegar' | 'desenhar';

export interface EstadoRevisao {
  tarjas: Tarja[];
  selecionada: string | null;
  modo: Modo;
}

export type AcaoRevisao =
  | { tipo: 'carregar'; paginas: PaginaResponse[] }
  | { tipo: 'alternarRejeicao'; id: string }
  | { tipo: 'marcarVista'; id: string }
  | { tipo: 'selecionar'; id: string | null }
  | { tipo: 'definirModo'; modo: Modo }
  | { tipo: 'adicionarManual'; pagina: number; bbox: BBox }
  | { tipo: 'ajustarBBox'; id: string; indice: number; bbox: BBox }
  | { tipo: 'removerManual'; id: string }
  | { tipo: 'trocarTipo'; id: string; type: string }
  | { tipo: 'definirTarjaDoTipo'; type: string; tarjar: boolean };

export const ESTADO_INICIAL: EstadoRevisao = {
  tarjas: [],
  selecionada: null,
  modo: 'navegar',
};

function daApi(entidade: EntidadeResponse): Tarja {
  const publicadaPeloPerfil = entidade.acao_sugerida === 'PUBLICAR';
  return {
    id: entidade.id,
    type: entidade.type,
    tipoOriginal: entidade.type,
    pagina: entidade.pagina,
    bboxes: entidade.bboxes,
    bboxesOriginais: entidade.bboxes,
    campo: entidade.bbox_campo ?? [],
    campoOriginal: entidade.bbox_campo ?? [],
    alternativas: entidade.tipos_alternativos ?? [],
    confidence: entidade.confidence,
    context: entidade.context,
    requiresReview: entidade.requires_review,
    validated: entidade.validated,
    textoOriginal: entidade.texto_original,
    origem: 'api',
    publicadaPeloPerfil,
    // A sugestão do perfil é o ponto de partida: CNPJ nasce "não tarjar".
    rejeitada: publicadaPeloPerfil,
    vista: false,
    ajustada: false,
  };
}

let contadorManual = 0;

function novaManual(pagina: number, bbox: BBox): Tarja {
  contadorManual += 1;
  return {
    id: `manual-${contadorManual}-${Date.now().toString(36)}`,
    type: TIPO_MANUAL,
    tipoOriginal: TIPO_MANUAL,
    pagina,
    bboxes: [bbox],
    bboxesOriginais: [bbox],
    // A área marcada é o próprio campo.
    campo: [],
    campoOriginal: [],
    // Sem tipo detectado, não há o que trocar.
    alternativas: [],
    confidence: null,
    context: null,
    requiresReview: false,
    validated: false,
    textoOriginal: null,
    origem: 'manual',
    publicadaPeloPerfil: false,
    rejeitada: false,
    // Nasce vista: quem a desenhou acabou de olhar para ela.
    vista: true,
    ajustada: false,
  };
}

function mapear(tarjas: Tarja[], id: string, f: (t: Tarja) => Tarja): Tarja[] {
  return tarjas.map((t) => (t.id === id ? f(t) : t));
}

export function reduzir(estado: EstadoRevisao, acao: AcaoRevisao): EstadoRevisao {
  switch (acao.tipo) {
    case 'carregar':
      return {
        ...ESTADO_INICIAL,
        tarjas: acao.paginas.flatMap((p) => p.entidades.map(daApi)),
      };

    case 'alternarRejeicao':
      return {
        ...estado,
        // Rejeitar também conta como ter olhado: a decisão foi tomada.
        tarjas: mapear(estado.tarjas, acao.id, (t) => ({
          ...t,
          rejeitada: !t.rejeitada,
          vista: true,
        })),
      };

    case 'marcarVista': {
      const alvo = estado.tarjas.find((t) => t.id === acao.id);
      if (!alvo || alvo.vista) return estado; // evita re-render a cada hover
      return { ...estado, tarjas: mapear(estado.tarjas, acao.id, (t) => ({ ...t, vista: true })) };
    }

    case 'selecionar':
      if (estado.selecionada === acao.id) return estado;
      return { ...estado, selecionada: acao.id };

    case 'definirModo':
      return { ...estado, modo: acao.modo, selecionada: null };

    case 'adicionarManual': {
      const tarja = novaManual(acao.pagina, acao.bbox);
      return {
        ...estado,
        tarjas: [...estado.tarjas, tarja],
        selecionada: tarja.id,
        // Uma tarja por vez: volta a navegar em vez de desenhar em série.
        modo: 'navegar',
      };
    }

    case 'ajustarBBox':
      // Só tarja manual: a borda de uma tarja da API não chega ao servidor
      // (ver `montarDecisoes`), e a tela não pode mostrar o que não sai.
      return {
        ...estado,
        tarjas: mapear(estado.tarjas, acao.id, (t) =>
          t.origem !== 'manual'
            ? t
            : {
                ...t,
                bboxes: t.bboxes.map((b, i) => (i === acao.indice ? acao.bbox : b)),
                ajustada: true,
                vista: true,
              },
        ),
      };

    case 'removerManual':
      return {
        ...estado,
        tarjas: estado.tarjas.filter((t) => t.id !== acao.id || t.origem !== 'manual'),
        selecionada: estado.selecionada === acao.id ? null : estado.selecionada,
      };

    case 'trocarTipo':
      // A tarja passa a ser a do tipo escolhido, com a geometria (tarja e
      // campo) que o servidor calculou para ele; voltar ao tipo detectado
      // restaura a original. Um tipo fora de `alternativas` é ignorado.
      // Trocar conta como ter olhado: a decisão foi tomada.
      return {
        ...estado,
        tarjas: mapear(estado.tarjas, acao.id, (t) => {
          if (t.origem !== 'api') return t;
          if (acao.type === t.tipoOriginal) {
            return {
              ...t,
              type: t.tipoOriginal,
              bboxes: t.bboxesOriginais,
              campo: t.campoOriginal,
              vista: true,
            };
          }
          const alternativa = t.alternativas.find((a) => a.type === acao.type);
          if (!alternativa) return t;
          return {
            ...t,
            type: alternativa.type,
            bboxes: alternativa.bboxes,
            campo: alternativa.bbox_campo ?? [],
            vista: true,
          };
        }),
      };

    case 'definirTarjaDoTipo':
      // Todas as tarjas da API do tipo ATUAL (uma trocada de PIS para CPF
      // conta como CPF, e a troca fica). NÃO marca como vista: a ação em
      // grupo não é ter olhado cada uma — as sinalizadas que continuarem
      // tarjadas continuam pendentes, e a confirmação de deixar visíveis
      // avisa quantas nunca foram abertas.
      if (!aceitaAcaoEmGrupo(acao.type)) return estado;
      return {
        ...estado,
        tarjas: estado.tarjas.map((t) =>
          t.origem === 'api' && t.type === acao.type ? { ...t, rejeitada: !acao.tarjar } : t,
        ),
      };

    default: {
      const _exaustivo: never = acao;
      return _exaustivo;
    }
  }
}

export interface Resumo {
  ativas: number;
  /** Não tarjadas por decisão de quem revisa (fora as do perfil, abaixo). */
  rejeitadas: number;
  /** Não tarjadas porque o perfil sugere publicar, e ninguém mudou. */
  publicadasPeloPerfil: number;
  sinalizadas: number;
  /** Sinalizadas, ainda ativas, que o usuário nunca abriu. É o que trava a confirmação. */
  pendentes: number;
  manuais: number;
  ajustadas: number;
  /** Ativas cujo tipo o revisor trocou. */
  corrigidas: number;
}

export function resumir(tarjas: Tarja[]): Resumo {
  const ativas = tarjas.filter((t) => !t.rejeitada);
  const publicadasPeloPerfil = tarjas.filter((t) => t.rejeitada && t.publicadaPeloPerfil).length;
  return {
    ativas: ativas.length,
    rejeitadas: tarjas.length - ativas.length - publicadasPeloPerfil,
    publicadasPeloPerfil,
    sinalizadas: ativas.filter((t) => t.requiresReview).length,
    pendentes: ativas.filter((t) => t.requiresReview && !t.vista).length,
    manuais: ativas.filter((t) => t.origem === 'manual').length,
    ajustadas: ativas.filter((t) => t.ajustada).length,
    corrigidas: ativas.filter(tipoCorrigido).length,
  };
}

export interface ContagemDoTipo {
  type: string;
  total: number;
  tarjadas: number;
  /** Não tarjadas: rejeitadas pelo revisor ou publicadas pelo perfil. */
  naoTarjadas: number;
  /** Ativas, sinalizadas para revisão e nunca abertas. */
  naoAbertas: number;
}

/** Contagem por tipo ATUAL, em ordem alfabética. Alimenta o painel e o modal final. */
export function porTipo(tarjas: Tarja[]): ContagemDoTipo[] {
  const grupos = new Map<string, ContagemDoTipo>();
  for (const t of tarjas) {
    const grupo = grupos.get(t.type) ?? {
      type: t.type,
      total: 0,
      tarjadas: 0,
      naoTarjadas: 0,
      naoAbertas: 0,
    };
    grupo.total += 1;
    if (t.rejeitada) {
      grupo.naoTarjadas += 1;
    } else {
      grupo.tarjadas += 1;
      if (t.requiresReview && !t.vista) grupo.naoAbertas += 1;
    }
    grupos.set(t.type, grupo);
  }
  return [...grupos.values()].sort((a, b) => a.type.localeCompare(b.type));
}

/**
 * O corpo de `POST /documentos/{id}/exportar`: uma decisão por tarja, sem
 * exceção — inclusive as rejeitadas (viram `PUBLICAR`) e as manuais.
 *
 * `entidade_id` é o `Tarja.id`: para uma tarja vinda da API é o mesmo id que
 * o servidor gerou (`EntidadeResponse.id`); para uma manual é o id sintético
 * de `novaManual`, que o servidor nunca viu — por isso toda tarja manual
 * carrega `bboxes`, aceita ou rejeitada, mesmo quando `PUBLICAR` não vai
 * usá-los: sem eles o servidor não tem como saber que o id é legítimo.
 *
 * `tipo` só vai numa tarja ativa com o tipo trocado: o servidor recusa troca
 * de tipo com `PUBLICAR`, e numa rejeitada a troca não tem efeito nenhum.
 */
export function montarDecisoes(tarjas: Tarja[]): DecisaoEntidade[] {
  return tarjas.map((t) => ({
    entidade_id: t.id,
    pagina: t.pagina,
    acao: t.rejeitada ? 'PUBLICAR' : 'TARJAR',
    ...(t.origem === 'manual' ? { bboxes: t.bboxes } : {}),
    ...(!t.rejeitada && tipoCorrigido(t) ? { tipo: t.type } : {}),
  }));
}

/**
 * Uma anotação visual (carimbo, destaque...) que encosta em tarja manual
 * ativa (Fase 19). Com ela por cima, a verificação reprova a exportação: a
 * área sob a tarja não sai toda preta. A redação não a apaga sozinha; quem
 * revisa decide se ela sai.
 */
export interface ConflitoDeAnotacao {
  anotacao: AnotacaoResponse;
  /** A chave de `chaveAnotacao`, para guardar a decisão. */
  chave: string;
  /** As tarjas manuais (ids) que ela toca. */
  tarjas: string[];
}

export function chaveAnotacao(a: { pagina: number; indice: number }): string {
  return `${a.pagina}:${a.indice}`;
}

/** Duas caixas se tocam (encostar conta: borda com borda). */
function seTocam(a: BBox, b: BBox): boolean {
  return a[0] <= b[2] && b[0] <= a[2] && a[1] <= b[3] && b[1] <= a[3];
}

/**
 * As anotações que encostam em alguma tarja manual ativa, na ordem em que o
 * servidor as listou. Uma tarja manual rejeitada não conta: ela não sai no
 * PDF, e a verificação não a confere.
 */
export function conflitosDeAnotacao(
  anotacoes: AnotacaoResponse[],
  tarjas: Tarja[],
): ConflitoDeAnotacao[] {
  const manuais = tarjas.filter((t) => t.origem === 'manual' && !t.rejeitada);
  const conflitos: ConflitoDeAnotacao[] = [];
  for (const anotacao of anotacoes) {
    const tocadas = manuais
      .filter((t) => t.pagina === anotacao.pagina && t.bboxes.some((b) => seTocam(b, anotacao.caixa)))
      .map((t) => t.id);
    if (tocadas.length > 0) {
      conflitos.push({ anotacao, chave: chaveAnotacao(anotacao), tarjas: tocadas });
    }
  }
  return conflitos;
}

/** Nome legível do subtipo PDF, para o painel. */
export function nomeDaAnotacao(subtipo: string): string {
  const nomes: Record<string, string> = {
    Stamp: 'Carimbo',
    Highlight: 'Marca-texto',
    Underline: 'Sublinhado',
    StrikeOut: 'Tachado',
    Squiggly: 'Sublinhado ondulado',
    Ink: 'Desenho à mão',
    Square: 'Retângulo',
    Circle: 'Círculo',
    Line: 'Linha',
    Polygon: 'Polígono',
    PolyLine: 'Polilinha',
    Caret: 'Marca de inserção',
    Watermark: "Marca d'água",
    FreeText: 'Caixa de texto',
  };
  return nomes[subtipo] ?? `Anotação (${subtipo})`;
}

/* --------------------------------------------------- Fase 21: navegação */

/**
 * Tipos que o perfil só sugere: chegam sem tarja e o revisor decide.
 * Endereço (Fase 21) e o hash do original (decisão de 23/12/2026).
 */
export const TIPOS_SUGESTAO: readonly string[] = ['ENDERECO', 'HASH_ORIGINAL'];

/** Nome do tipo para a tela. Tipo desconhecido aparece como veio. */
export function nomeDoTipo(type: string): string {
  const nomes: Record<string, string> = {
    CPF: 'CPF',
    CPF_MASCARADO: 'CPF já mascarado',
    CNPJ: 'CNPJ',
    RG: 'RG',
    PIS: 'PIS',
    TITULO_ELEITOR: 'Título de eleitor',
    CNS: 'Cartão SUS',
    PROCESSO_CNJ: 'Processo',
    CARTAO_CREDITO: 'Cartão de crédito',
    EMAIL: 'E-mail',
    TELEFONE: 'Telefone',
    CEP: 'CEP',
    DATA_NASCIMENTO: 'Data de nascimento',
    AGENCIA_CONTA: 'Agência e conta',
    CHAVE_PIX: 'Chave Pix',
    CID: 'CID',
    NOME: 'Nome',
    ENDERECO: 'Endereço',
    LINK_VALIDACAO: 'Link de validação',
    CODIGO_VALIDACAO: 'Código de validação',
    HASH_ORIGINAL: 'Hash do original',
    ENDERECO_IP: 'Endereço de IP',
    QR_CODE: 'QR code',
    [TIPO_MANUAL]: 'Tarja manual',
  };
  return nomes[type] ?? type;
}

/** "1 tarja", "2 tarjas": o número e a palavra certa. */
export function plural(n: number, singular: string, varios: string): string {
  return `${n} ${n === 1 ? singular : varios}`;
}

/**
 * Precisa de alguém olhar: sinalizada pelo detector e ainda vai sair
 * tarjada. É a mesma regra que trava a confirmação (`Resumo.pendentes`),
 * sem o "ainda não aberta" — o filtro não pode esvaziar enquanto se navega.
 */
export function paraConferir(tarja: Tarja): boolean {
  return tarja.requiresReview && !tarja.rejeitada;
}

/** Por que a tarja está aqui, em poucas palavras, para a barra de navegação. */
export function motivoDe(tarja: Tarja): string {
  if (tarja.origem === 'manual') return 'marcada à mão';
  if (tarja.type === TIPO_CPF_MASCARADO) {
    return 'já mascarado no original: não sai tarjado, confira';
  }
  if (tipoCorrigido(tarja)) return `tipo corrigido (detectado como ${nomeDoTipo(tarja.tipoOriginal)})`;
  if (tarja.publicadaPeloPerfil) {
    if (tarja.type === 'HASH_ORIGINAL') {
      return 'sugestão: impressão digital do original, sem dado pessoal; fica visível se ninguém tarjar';
    }
    return TIPOS_SUGESTAO.includes(tarja.type)
      ? 'sugestão: fica visível se ninguém tarjar'
      : 'publicado pelo perfil';
  }
  if (tarja.rejeitada) return 'você marcou para não tarjar: fica visível';
  if (tarja.type === 'QR_CODE') return 'QR code: pode levar ao documento original';
  if (tarja.type === 'LINK_VALIDACAO' || tarja.type === 'CODIGO_VALIDACAO') {
    return 'leva ao documento original sem tarja';
  }
  if (tarja.requiresReview) return 'para conferir: o detector não tem certeza';
  if (tarja.validated && tarja.context === null) return 'validado pelo dígito, sem rótulo ao lado';
  if (tarja.validated) return 'validado pelo dígito';
  return tarja.context !== null ? `achado pelo rótulo "${tarja.context}"` : 'achado pelo formato';
}

/** O filtro da navegação: tudo, só o que conferir, ou um tipo. */
export type FiltroNavegacao = { tipo: 'todos' } | { tipo: 'conferir' } | { tipo: 'tipo'; type: string };

export const FILTRO_TODOS: FiltroNavegacao = { tipo: 'todos' };

function passaNoFiltro(tarja: Tarja, filtro: FiltroNavegacao): boolean {
  switch (filtro.tipo) {
    case 'todos':
      return true;
    case 'conferir':
      return paraConferir(tarja);
    case 'tipo':
      return tarja.type === filtro.type;
  }
}

/**
 * A ordem de leitura: página, depois de cima para baixo, depois da
 * esquerda para a direita — a ordem em que o "Localizar" do Word anda.
 */
export function ordemDeLeitura(tarjas: Tarja[]): Tarja[] {
  const topo = (t: Tarja) => (t.campo[0] ?? t.bboxes[0])?.[1] ?? 0;
  const esquerda = (t: Tarja) => (t.campo[0] ?? t.bboxes[0])?.[0] ?? 0;
  return [...tarjas].sort(
    (a, b) => a.pagina - b.pagina || topo(a) - topo(b) || esquerda(a) - esquerda(b),
  );
}

export function itensDaNavegacao(tarjas: Tarja[], filtro: FiltroNavegacao): Tarja[] {
  return ordemDeLeitura(tarjas.filter((t) => passaNoFiltro(t, filtro)));
}

/**
 * O próximo (`passo` 1) ou o anterior (-1) na lista, dando a volta no fim.
 * Sem item atual na lista, "próximo" vai ao primeiro e "anterior" ao último.
 */
export function vizinho(itens: Tarja[], atual: string | null, passo: 1 | -1): Tarja | null {
  if (itens.length === 0) return null;
  const i = itens.findIndex((t) => t.id === atual);
  if (i === -1) return passo === 1 ? itens[0]! : itens[itens.length - 1]!;
  return itens[(i + passo + itens.length) % itens.length]!;
}
