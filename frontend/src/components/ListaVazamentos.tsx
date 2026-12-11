/**
 * O que a verificação pós-redação achou, e onde — para o revisor corrigir.
 *
 * Antes a tela dizia só "a verificação reprovou". Agora cada achado vira uma
 * linha com o tipo, a página e o motivo em português, e um botão que leva
 * até o lugar na página, onde ele aparece contornado em vermelho. O valor
 * nunca vem da API; o `detalhe` técnico fica no `title` da linha.
 */
import type { VazamentoVerificacao } from '../types';

interface Props {
  vazamentos: VazamentoVerificacao[];
  /** Leva a tela até o achado; ausente, a linha não oferece o botão. */
  onVer?: (indice: number) => void;
}

const SEM_PAGINA: Record<string, string> = {
  metadados: 'metadados do arquivo (autor, título, assunto…) ainda com conteúdo',
  acroform: 'campo de formulário do PDF ainda com conteúdo',
  anexo: 'arquivo anexado dentro do PDF',
  javascript: 'JavaScript dentro do PDF',
  optional_content: 'camada opcional (OCG) dentro do PDF',
  anotacao: 'anotação do PDF (comentário, carimbo, destaque) com texto ou oculta',
  miniatura: 'miniatura da página, que é uma imagem de antes da tarja',
  marcador: 'marcador ou sumário do PDF com texto',
};

/** O motivo, em português, de um achado. */
export function motivoDoVazamento(v: VazamentoVerificacao): string {
  if (v.origem === 'texto') {
    const tipo = v.tipo ?? 'dado';
    if (v.detalhe.includes('devia estar oculto')) {
      return 'dígito do CPF que devia ficar escondido continua legível ao lado da tarja';
    }
    if (v.detalhe.includes('tarja inteira')) {
      return `${tipo} devia sair todo tarjado, mas parte dos dígitos continua legível`;
    }
    return `${tipo} marcado para tarjar continua legível no PDF exportado (texto ou imagem)`;
  }
  if (v.origem === 'tarja_manual') {
    const problemas = v.detalhe.split(': ').slice(1).join(': ');
    const partes: string[] = [];
    if (problemas.includes('caractere')) partes.push('ainda tem texto embaixo dela');
    if (problemas.includes('preta')) partes.push('a área não ficou toda preta');
    return `tarja manual não cobriu tudo${partes.length ? `: ${partes.join(' e ')}` : ''}`;
  }
  return SEM_PAGINA[v.origem] ?? `problema do tipo "${v.origem}"`;
}

/** Os achados que o revisor resolve na tela: têm página. */
function corrigivelNaTela(v: VazamentoVerificacao): boolean {
  return v.origem === 'texto' || v.origem === 'tarja_manual';
}

export default function ListaVazamentos({ vazamentos, onVer }: Props) {
  if (vazamentos.length === 0) return null;
  const algumSemCorrecao = vazamentos.some((v) => !corrigivelNaTela(v));

  return (
    <>
      <ul className="vazamentos">
        {vazamentos.map((v, indice) => (
          <li key={indice} className="vazamentos__item" title={v.detalhe}>
            <span className="vazamentos__onde">
              {v.tipo ?? (v.origem === 'tarja_manual' ? 'Tarja manual' : 'Arquivo')}
              {v.pagina !== null && ` · página ${v.pagina + 1}`}
            </span>{' '}
            — {motivoDoVazamento(v)}
            {onVer && v.pagina !== null && (
              <>
                {' '}
                <button type="button" className="botao botao--link" onClick={() => onVer(indice)}>
                  Ver na página
                </button>
              </>
            )}
          </li>
        ))}
      </ul>
      <p className="vazamentos__dica">
        Para corrigir: vá até o lugar contornado em vermelho, desenhe uma tarja manual (tecla T) por
        cima e exporte de novo.
        {algumSemCorrecao &&
          ' Os itens sem página são do arquivo em si e deviam ser limpos automaticamente — se aparecerem, é bug do programa.'}
      </p>
    </>
  );
}
