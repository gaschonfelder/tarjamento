/**
 * Painel lateral: o resumo, a contagem por tipo e a legenda (Fase 21).
 *
 * Não lista mais cada tarja: o percurso item a item é da barra de navegação
 * (`Navegador`). Aqui ficam só os números — derivados das tarjas a cada
 * render, sem contador guardado que possa sair de sincronia.
 *
 * Clicar num tipo filtra a navegação por ele e mostra as ações em grupo
 * ("Tarjar todos" / "Não tarjar todos") só daquele tipo.
 */
import type { FiltroNavegacao, Resumo, Tarja } from '../state/revisao';
import {
  aceitaAcaoEmGrupo,
  nomeDoTipo,
  porTipo,
  tarjaParcial,
  TIPO_CPF_MASCARADO,
  TIPOS_SUGESTAO,
} from '../state/revisao';

interface Props {
  resumo: Resumo;
  tarjas: Tarja[];
  filtro: FiltroNavegacao;
  onFiltro: (filtro: FiltroNavegacao) => void;
  /** "Tarjar todos" (`true`) ou "Não tarjar todos" (`false`) de um tipo. */
  onDefinirTipo: (type: string, tarjar: boolean) => void;
  onDescartar: () => void;
}

/** O que dizer ao lado do nome quando o tipo não está todo tarjado. */
function situacao(type: string, tarjadas: number, total: number, doPerfil: boolean): string {
  if (type === TIPO_CPF_MASCARADO) return 'não sai tarjado';
  if (tarjadas === total) return '';
  if (tarjadas === 0) {
    if (TIPOS_SUGESTAO.includes(type)) return 'sugestão, sem tarja';
    return doPerfil ? 'publicado' : 'nenhum tarjado';
  }
  return `${tarjadas} tarjado${tarjadas === 1 ? '' : 's'}`;
}

export default function PainelResumo({
  resumo,
  tarjas,
  filtro,
  onFiltro,
  onDefinirTipo,
  onDescartar,
}: Props) {
  const grupos = porTipo(tarjas);
  const visiveis = resumo.rejeitadas + resumo.publicadasPeloPerfil;
  const tipoFiltrado = filtro.tipo === 'tipo' ? filtro.type : null;

  return (
    <aside className="painel">
      <h2 className="painel__titulo">Resumo</h2>

      <dl className="painel__numeros">
        <div className="painel__numero">
          <dt>vão ser tarjadas</dt>
          <dd>{resumo.ativas}</dd>
        </div>
        <div className="painel__numero">
          <dt>ficam visíveis</dt>
          <dd>{visiveis}</dd>
        </div>
        <div className={`painel__numero ${resumo.pendentes > 0 ? 'painel__numero--alerta' : ''}`}>
          <dt>
            <button
              type="button"
              className="botao--link"
              onClick={() => onFiltro({ tipo: 'conferir' })}
              title="Sinalizadas que você ainda não abriu. Clique para navegar só pelas que o detector pede para conferir."
            >
              falta conferir
            </button>
          </dt>
          <dd>{resumo.pendentes}</dd>
        </div>
      </dl>

      {(resumo.manuais > 0 || resumo.ajustadas > 0 || resumo.corrigidas > 0) && (
        <p className="painel__extra">
          {[
            resumo.manuais > 0 && `${resumo.manuais} marcada${resumo.manuais === 1 ? '' : 's'} à mão`,
            resumo.ajustadas > 0 && `${resumo.ajustadas} com borda ajustada`,
            resumo.corrigidas > 0 && `${resumo.corrigidas} com tipo corrigido`,
          ]
            .filter(Boolean)
            .join(' · ')}
        </p>
      )}

      {grupos.length > 0 && (
        <section>
          <h3 className="painel__subtitulo">
            Por tipo <span className="painel__total">{tarjas.length} no total</span>
          </h3>
          <ul className="painel__grupos">
            {grupos.map((g) => {
              const ativo = tipoFiltrado === g.type;
              const doPerfil = tarjas.some((t) => t.type === g.type && t.publicadaPeloPerfil);
              const nota = situacao(g.type, g.tarjadas, g.total, doPerfil);
              return (
                <li key={g.type} className={`grupo ${ativo ? 'grupo--ativo' : ''}`}>
                  <button
                    type="button"
                    className="grupo__linha"
                    aria-pressed={ativo}
                    onClick={() => onFiltro(ativo ? { tipo: 'todos' } : { tipo: 'tipo', type: g.type })}
                    title={ativo ? 'Voltar a navegar por todos' : 'Navegar só por este tipo'}
                  >
                    <span className="grupo__tipo">
                      {nomeDoTipo(g.type)}
                      {nota && <span className="grupo__nota"> · {nota}</span>}
                    </span>
                    <span className="grupo__contagem">{g.total}</span>
                  </button>
                  {ativo && aceitaAcaoEmGrupo(g.type) && (
                    <span className="grupo__botoes">
                      <button
                        type="button"
                        className="botao botao--pequeno"
                        disabled={g.tarjadas === g.total}
                        onClick={() => onDefinirTipo(g.type, true)}
                      >
                        Tarjar todos
                      </button>
                      <button
                        type="button"
                        className="botao botao--pequeno"
                        disabled={g.tarjadas === 0}
                        onClick={() => onDefinirTipo(g.type, false)}
                      >
                        Não tarjar todos
                      </button>
                    </span>
                  )}
                </li>
              );
            })}
          </ul>
          <p className="painel__dica">
            Clique num tipo para navegar só por ele e para tarjar ou soltar todos de uma vez.
          </p>
        </section>
      )}

      <details className="painel__legenda-bloco">
        <summary>O que significa cada cor</summary>
        <ul className="painel__legenda">
          <li>
            <span className="amostra amostra--padrao" />
            Vai ser tarjado
          </li>
          <li>
            <span className="amostra amostra--sem_contexto" />
            Vai ser tarjado: validado pelo dígito, sem rótulo ao lado
          </li>
          <li>
            <span className="amostra amostra--revisao" />
            Conferir antes de exportar
          </li>
          <li>
            <span className="amostra amostra--visivel" />
            Sugestão ou publicado: fica visível
          </li>
          <li>
            <span className="amostra amostra--manual" />
            Tarja manual
          </li>
          <li>
            <span className="amostra amostra--corrigida" />
            Tipo corrigido por você
          </li>
          <li>
            <span className="amostra amostra--mascarado" />
            Já mascarado no original: não sai tarjado, confira
          </li>
          {/* Só quando há alguma: um backend anterior ao campo não a produz. */}
          {tarjas.some(tarjaParcial) && (
            <li>
              <span className="amostra amostra--parcial" />
              CPF parcial: só as pontas preenchidas saem tarjadas; o meio fica visível
            </li>
          )}
          {/* Fase 21 (A14): o detector de endereço é simples; dizer o que fica de fora. */}
          {tarjas.some((t) => t.type === 'ENDERECO') && (
            <li className="painel__legenda-nota">
              Endereço é só sugestão e chega sem tarja. Só rua ou avenida com número é achado;
              bairro e cidade precisam de tarja manual.
            </li>
          )}
        </ul>
      </details>

      <div className="painel__rodape">
        <button type="button" className="botao botao--discreto" onClick={onDescartar}>
          Descartar e recomeçar
        </button>
      </div>
    </aside>
  );
}
