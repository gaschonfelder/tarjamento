/**
 * A barra de navegação item a item, no jeito do "Localizar" do Word (Fase 21).
 *
 * Em vez da lista de todas as tarjas no painel, um item por vez: as setas
 * levam ao anterior ou ao próximo, a página rola até ele e a tarja fica
 * selecionada. A barra mostra o tipo, a página, o motivo e o valor, e o
 * botão de tarjar ou não. Os atalhos de teclado moram em
 * `RevisaoDocumento`, que já cuida do T e do Esc.
 */
import type { MouseEvent } from 'react';
import type { FiltroNavegacao, Tarja } from '../state/revisao';
import {
  motivoDe,
  nomeDoTipo,
  paraConferir,
  porTipo,
  TIPO_CPF_MASCARADO,
} from '../state/revisao';

interface Props {
  tarjas: Tarja[];
  /** Os itens do filtro atual, já na ordem de leitura. */
  itens: Tarja[];
  selecionada: string | null;
  filtro: FiltroNavegacao;
  onFiltro: (filtro: FiltroNavegacao) => void;
  onAnterior: () => void;
  onProximo: () => void;
  onAlternar: (id: string) => void;
}

function valorDoFiltro(filtro: FiltroNavegacao): string {
  return filtro.tipo === 'tipo' ? `tipo:${filtro.type}` : filtro.tipo;
}

function filtroDoValor(valor: string): FiltroNavegacao {
  if (valor.startsWith('tipo:')) return { tipo: 'tipo', type: valor.slice(5) };
  return valor === 'conferir' ? { tipo: 'conferir' } : { tipo: 'todos' };
}

/** Não deixa o botão roubar o foco: o Espaço seguinte é do atalho, não dele. */
function semFoco(evento: MouseEvent) {
  evento.preventDefault();
}

export default function Navegador({
  tarjas,
  itens,
  selecionada,
  filtro,
  onFiltro,
  onAnterior,
  onProximo,
  onAlternar,
}: Props) {
  const posicao = itens.findIndex((t) => t.id === selecionada);
  const atual = posicao >= 0 ? itens[posicao] : undefined;
  const conferir = tarjas.filter(paraConferir).length;
  // O CPF já mascarado nunca sai tarjado: o botão não teria efeito no PDF.
  const alternavel = atual !== undefined && atual.type !== TIPO_CPF_MASCARADO;

  return (
    <div className="navegador" role="toolbar" aria-label="Navegar pelas tarjas">
      <label className="navegador__filtro">
        <span>Mostrar</span>
        <select value={valorDoFiltro(filtro)} onChange={(e) => onFiltro(filtroDoValor(e.target.value))}>
          <option value="todos">Todos ({tarjas.length})</option>
          <option value="conferir">Para conferir ({conferir})</option>
          {porTipo(tarjas).map((g) => (
            <option key={g.type} value={`tipo:${g.type}`}>
              {nomeDoTipo(g.type)} ({g.total})
            </option>
          ))}
        </select>
      </label>

      <div className="navegador__setas">
        <button
          type="button"
          className="botao botao--pequeno"
          onMouseDown={semFoco}
          onClick={onAnterior}
          disabled={itens.length === 0}
          title="Anterior (↑ ou P)"
          aria-label="Anterior"
          aria-keyshortcuts="ArrowUp P"
        >
          ↑
        </button>
        <button
          type="button"
          className="botao botao--pequeno"
          onMouseDown={semFoco}
          onClick={onProximo}
          disabled={itens.length === 0}
          title="Próximo (↓ ou N)"
          aria-label="Próximo"
          aria-keyshortcuts="ArrowDown N"
        >
          ↓
        </button>
        <span className="navegador__posicao" aria-live="polite">
          {itens.length === 0 ? 'nenhum item' : `${atual ? posicao + 1 : '–'} de ${itens.length}`}
        </span>
      </div>

      <div className="navegador__atual">
        {atual ? (
          <>
            <span className={`navegador__tipo ${atual.rejeitada ? 'navegador__tipo--visivel' : ''}`}>
              {nomeDoTipo(atual.type)}
            </span>
            <span className="navegador__onde">
              p. {atual.pagina + 1} · {motivoDe(atual)}
            </span>
            {atual.textoOriginal !== null && (
              <span className="navegador__valor" title="O valor encontrado">
                {atual.textoOriginal}
              </span>
            )}
          </>
        ) : (
          <span className="navegador__onde">
            {itens.length === 0
              ? 'Nada neste filtro.'
              : 'Use ↓ para ir ao primeiro item. Cada item leva até a página dele.'}
          </span>
        )}
      </div>

      {atual && (
        <button
          type="button"
          className={`botao ${atual.rejeitada ? 'botao--primario' : ''}`}
          onMouseDown={semFoco}
          onClick={() => onAlternar(atual.id)}
          disabled={!alternavel}
          title={
            alternavel
              ? 'Atalho: Espaço'
              : 'O CPF já mascarado no original não sai tarjado; marque uma tarja manual por cima se precisar'
          }
          aria-keyshortcuts="Space"
        >
          {atual.rejeitada ? 'Tarjar' : 'Não tarjar'}
        </button>
      )}

      <p className="navegador__dica">
        Atalhos: ↑ ↓ ou N / P para ir e voltar, Espaço para tarjar ou não.
      </p>
    </div>
  );
}
