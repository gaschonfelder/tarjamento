/**
 * Espelho dos schemas Pydantic de `src/redator/api/schemas.py`.
 *
 * Os nomes são os do backend, em snake_case, sem tradução: o que chega da
 * rede fica exatamente como chegou. A conversão para o modelo de trabalho da
 * tela (`Tarja`, em `state/revisao.ts`) acontece num lugar só, e é lá que os
 * campos ganham nome de front.
 */

/** `(x0, y0, x1, y1)` em PONTOS da página, origem no canto superior esquerdo. */
export type BBox = [number, number, number, number];

export type JobStatus = 'recebido' | 'processando' | 'pronto' | 'erro';

/**
 * Um tipo para o qual o revisor pode trocar a entidade, com a tarja que esse
 * tipo teria — calculada pelo servidor, a mesma que a exportação aplica.
 */
export interface TipoAlternativo {
  type: string;
  bboxes: BBox[];
  /** O campo inteiro, igual ao da entidade. Ausente num backend anterior. */
  bbox_campo?: BBox[];
}

export interface EntidadeResponse {
  id: string;
  type: string;
  confidence: number;
  context: string | null;
  requires_review: boolean;
  validated: boolean;
  /** A geometria de REDAÇÃO: o que sai tarjado no PDF final. */
  bboxes: BBox[];
  /**
   * O campo inteiro (uma caixa por linha), só para a tela: é a área de
   * clique. Difere de `bboxes` no CPF de tarja parcial, em que `bboxes` são
   * só os dígitos das pontas. O servidor nunca tarja por ele. Ausente num
   * backend anterior ao campo.
   */
  bbox_campo?: BBox[];
  /** O VALOR REAL do dado. É o que o hover mostra por baixo da tarja. */
  texto_original: string;
  pagina: number;
  /** Trocas de tipo permitidas. Ausente num backend anterior ao campo. */
  tipos_alternativos?: TipoAlternativo[];
  /**
   * O que o perfil faria (CNPJ e processo: `PUBLICAR`). A tela parte dela;
   * quem decide continua sendo a decisão enviada na exportação. Ausente num
   * backend anterior ao campo — aí tudo parte de `TARJAR`, como antes.
   */
  acao_sugerida?: AcaoDecisao;
}

export interface PaginaResponse {
  numero: number;
  /** Em pontos. É a mesma unidade das bboxes — daí sair a escala do overlay. */
  largura: number;
  altura: number;
  entidades: EntidadeResponse[];
}

export interface JobResponse {
  id: string;
  status: JobStatus;
  progresso: number | null;
  erro: string | null;
  /** Só vem preenchido em `pronto`. `null` != `[]` (documento sem entidade). */
  paginas: PaginaResponse[] | null;
  expira_em: string;
}

export type AcaoDecisao = 'TARJAR' | 'PUBLICAR';

/**
 * A decisão final do revisor para uma tarja, para `POST .../exportar`.
 *
 * `bboxes` só vai preenchido para uma tarja MANUAL: o servidor nunca viu essa
 * área — não existe `entidade_id` dela no resultado original —, então é a
 * única forma de dizer onde redigir. Para uma tarja vinda da API, o servidor
 * já sabe onde ela está e `bboxes` fica de fora.
 *
 * `tipo` só vai quando o revisor trocou o tipo de uma tarja da API, e só com
 * `TARJAR`: é um dos `tipos_alternativos` dela, e o servidor confere de novo.
 */
export interface DecisaoEntidade {
  entidade_id: string;
  pagina: number;
  acao: AcaoDecisao;
  bboxes?: BBox[];
  tipo?: string;
}

/**
 * Uma anotação que desenha na página (carimbo, destaque, tinta...), como o
 * servidor a lista em `GET .../anotacoes` (Fase 19). `caixa` está no espaço
 * da página EXIBIDA, o mesmo das tarjas manuais. `indice` é a posição dela
 * no `/Annots` da página: é por ele que se pede a remoção.
 */
export interface AnotacaoResponse {
  pagina: number;
  indice: number;
  subtipo: string;
  caixa: BBox;
}

/** Uma anotação que o revisor mandou remover na exportação. */
export interface AnotacaoRemovida {
  pagina: number;
  indice: number;
}

export interface ExportarRequest {
  decisoes: DecisaoEntidade[];
  /** Ausente ou vazio: nenhuma anotação visual sai do PDF. */
  anotacoes_removidas?: AnotacaoRemovida[];
}

/** As entidades do resultado original que ficaram sem decisão — erro 400. */
/**
 * Um achado da verificação pós-redação que reprovou a exportação.
 *
 * Nunca traz o valor: `detalhe` é o motivo em texto e `caixas` só o lugar,
 * em pontos, no espaço da página como é exibida (o mesmo das tarjas).
 * `pagina` é `null` no que não está numa página (metadado, anexo,
 * marcador); `caixas` vem vazia quando não há onde apontar.
 */
export interface VazamentoVerificacao {
  origem: string;
  pagina: number | null;
  tipo: string | null;
  detalhe: string;
  caixas: BBox[];
}

export interface EntidadeFaltando {
  entidade_id: string;
  pagina: number;
  type: string;
}
