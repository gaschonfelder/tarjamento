/**
 * Painel lateral: contagem ao vivo, legenda das cores e as ações da revisão.
 *
 * A contagem é derivada das tarjas a cada render — não há contador guardado
 * em lugar nenhum, então não existe o bug clássico de ele sair de sincronia
 * com a lista.
 */
import type { ConflitoDeAnotacao, Resumo, Tarja } from '../state/revisao';
import {
  aceitaAcaoEmGrupo,
  aparenciaDe,
  nomeDaAnotacao,
  porTipo,
  tarjaParcial,
  tipoCorrigido,
} from '../state/revisao';

interface Props {
  resumo: Resumo;
  tarjas: Tarja[];
  selecionada: string | null;
  modo: 'navegar' | 'desenhar';
  escala: number;
  onSelecionar: (id: string | null) => void;
  /** Anotações visuais que encostam em tarja manual ativa (Fase 19). */
  conflitos: ConflitoDeAnotacao[];
  /** As que o revisor mandou remover, por `chaveAnotacao`. */
  anotacoesRemovidas: ReadonlySet<string>;
  /** A lista de anotações não veio do servidor: o aviso não é confiável. */
  erroAnotacoes: string | null;
  onAlternarRemocao: (chave: string) => void;
  /** "Tarjar todos" (`true`) ou "Não tarjar todos" (`false`) de um tipo. */
  onDefinirTipo: (type: string, tarjar: boolean) => void;
  onAlternarModo: () => void;
  onZoom: (escala: number) => void;
  onFinalizar: () => void;
  onDescartar: () => void;
}

const ROTULOS: Record<ReturnType<typeof aparenciaDe>, string> = {
  padrao: 'Detectada com âncora no texto',
  sem_contexto: 'Validada, mas sem âncora textual próxima',
  revisao: 'Sinalizada para revisão',
  manual: 'Marcada à mão',
  mascarado: 'Já mascarado no original — NÃO será tarjado no PDF final; confira manualmente',
  corrigida: 'Tipo corrigido pelo revisor — a tarja segue o tipo escolhido',
};

export default function PainelResumo({
  resumo,
  tarjas,
  selecionada,
  modo,
  escala,
  onSelecionar,
  conflitos,
  anotacoesRemovidas,
  erroAnotacoes,
  onAlternarRemocao,
  onDefinirTipo,
  onAlternarModo,
  onZoom,
  onFinalizar,
  onDescartar,
}: Props) {
  const pendentes = tarjas.filter((t) => !t.rejeitada && t.requiresReview && !t.vista);
  const grupos = porTipo(tarjas.filter((t) => t.origem === 'api')).filter((g) =>
    aceitaAcaoEmGrupo(g.type),
  );
  const doPerfil = tarjas.filter((t) => t.publicadaPeloPerfil);
  const daRevisao = tarjas.filter((t) => !t.publicadaPeloPerfil);

  function item(t: Tarja) {
    return (
      <li key={t.id}>
        <button
          type="button"
          className={[
            'item',
            `item--${aparenciaDe(t)}`,
            t.rejeitada ? 'item--rejeitada' : '',
            selecionada === t.id ? 'item--selecionada' : '',
          ]
            .filter(Boolean)
            .join(' ')}
          onClick={() => onSelecionar(selecionada === t.id ? null : t.id)}
        >
          <span className="item__tipo">
            {tipoCorrigido(t) ? `${t.tipoOriginal} → ${t.type}` : t.type}
          </span>
          <span className="item__pagina">p. {t.pagina + 1}</span>
          {t.requiresReview && !t.vista && !t.rejeitada && (
            <span className="item__pendente" title="Ainda não revisada">
              •
            </span>
          )}
        </button>
      </li>
    );
  }

  return (
    <aside className="painel">
      <h2 className="painel__titulo">Revisão</h2>

      <dl className="painel__numeros">
        <div className="painel__numero">
          <dt>Tarjas ativas</dt>
          <dd>{resumo.ativas}</dd>
        </div>
        <div className="painel__numero">
          <dt>Rejeitadas</dt>
          <dd>{resumo.rejeitadas}</dd>
        </div>
        <div className="painel__numero">
          <dt>Publicadas pelo perfil</dt>
          <dd>{resumo.publicadasPeloPerfil}</dd>
        </div>
        <div className={`painel__numero ${resumo.sinalizadas > 0 ? 'painel__numero--alerta' : ''}`}>
          <dt>Sinalizadas para revisão</dt>
          <dd>{resumo.sinalizadas}</dd>
        </div>
      </dl>

      {(resumo.manuais > 0 || resumo.ajustadas > 0) && (
        <p className="painel__extra">
          {resumo.manuais > 0 && `${resumo.manuais} marcada(s) à mão`}
          {resumo.manuais > 0 && resumo.ajustadas > 0 && ' · '}
          {resumo.ajustadas > 0 && `${resumo.ajustadas} com borda ajustada`}
        </p>
      )}

      {resumo.corrigidas > 0 && (
        <p className="painel__extra">{resumo.corrigidas} com tipo corrigido</p>
      )}

      {pendentes.length > 0 && (
        <div className="painel__aviso">
          <strong>{pendentes.length}</strong> sinalizada(s) que você ainda não abriu. Passe o mouse
          sobre cada uma para ver o valor antes de finalizar.
        </div>
      )}

      {erroAnotacoes && (
        <div className="painel__aviso painel__aviso--erro">
          Não consegui listar as anotações do documento ({erroAnotacoes}). Um carimbo ou
          marca-texto por cima de uma tarja manual pode reprovar a exportação.
        </div>
      )}

      {conflitos.length > 0 && (
        <div className="painel__aviso painel__aviso--erro painel__anotacoes">
          <p>
            <strong>{conflitos.length}</strong> anotação(ões) do documento encostam em tarja manual.
            Enquanto ficarem, a verificação reprova a exportação: a área sob a tarja não sai toda
            preta. Nada é removido sem o seu clique.
          </p>
          <ul>
            {conflitos.map((c) => {
              const removida = anotacoesRemovidas.has(c.chave);
              return (
                <li key={c.chave} className={removida ? 'painel__anotacao--removida' : ''}>
                  <button
                    type="button"
                    className="botao botao--discreto botao--pequeno"
                    onClick={() => onSelecionar(c.tarjas[0] ?? null)}
                    title="Mostrar a tarja manual que ela toca"
                  >
                    {nomeDaAnotacao(c.anotacao.subtipo)} · p. {c.anotacao.pagina + 1}
                  </button>
                  <button
                    type="button"
                    className="botao botao--pequeno"
                    onClick={() => onAlternarRemocao(c.chave)}
                  >
                    {removida ? 'Manter anotação' : 'Remover anotação'}
                  </button>
                  {removida && <span className="painel__dica">será removida do PDF</span>}
                </li>
              );
            })}
          </ul>
        </div>
      )}

      <div className="painel__acoes">
        <button
          type="button"
          className={`botao ${modo === 'desenhar' ? 'botao--ativo' : ''}`}
          onClick={onAlternarModo}
          title={
            modo === 'desenhar'
              ? 'Cancelar a marcação (atalho: Esc)'
              : 'Desenhar uma tarja sobre a página (atalho: T)'
          }
          aria-keyshortcuts={modo === 'desenhar' ? 'Escape' : 'T'}
        >
          {modo === 'desenhar' ? 'Cancelar marcação (Esc)' : 'Adicionar tarja manual (T)'}
        </button>
        {modo === 'desenhar' && (
          <p className="painel__dica">
            Clique e arraste sobre a página para marcar a área. Esc cancela.
          </p>
        )}
      </div>

      <div className="painel__zoom">
        <span>Zoom</span>
        <button type="button" className="botao botao--pequeno" onClick={() => onZoom(escala - 0.25)}>
          −
        </button>
        <span className="painel__escala">{Math.round(escala * 100)}%</span>
        <button type="button" className="botao botao--pequeno" onClick={() => onZoom(escala + 0.25)}>
          +
        </button>
      </div>

      <h3 className="painel__subtitulo">Legenda</h3>
      <ul className="painel__legenda">
        {(['padrao', 'sem_contexto', 'revisao', 'manual', 'mascarado', 'corrigida'] as const).map((a) => (
          <li key={a}>
            <span className={`amostra amostra--${a}`} />
            {ROTULOS[a]}
          </li>
        ))}
        {/* Só quando há alguma: um backend anterior ao campo não a produz. */}
        {tarjas.some(tarjaParcial) && (
          <li>
            <span className="amostra amostra--parcial" />
            CPF com tarja parcial — só as pontas (preenchidas) saem tarjadas; o meio, só
            contornado, fica visível no PDF final
          </li>
        )}
        {/* Fase 21 (A14): o detector de endereço é simples; dizer o que fica de fora. */}
        {tarjas.some((t) => t.type === 'ENDERECO') && (
          <li className="painel__legenda-nota">
            Endereço é só sugestão: chega sem tarja, em "Publicados pelo perfil". Só rua/avenida
            com número é sinalizado; bairro e cidade precisam de tarja manual.
          </li>
        )}
      </ul>

      {grupos.length > 0 && (
        <>
          <h3 className="painel__subtitulo">Por tipo</h3>
          <ul className="painel__grupos">
            {grupos.map((g) => (
              <li key={g.type} className="grupo">
                <span className="grupo__tipo">{g.type}</span>
                <span className="grupo__contagem">
                  {g.tarjadas}/{g.total} tarjada(s)
                </span>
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
              </li>
            ))}
          </ul>
        </>
      )}

      <h3 className="painel__subtitulo">Tarjas ({daRevisao.length})</h3>
      <ul className="painel__lista">{daRevisao.map(item)}</ul>

      {doPerfil.length > 0 && (
        <details className="painel__perfil">
          <summary>
            Publicados pelo perfil ({doPerfil.length}) — CNPJ, processo e endereço não são
            tarjados por padrão
          </summary>
          <ul className="painel__lista">{doPerfil.map(item)}</ul>
        </details>
      )}

      <div className="painel__rodape">
        <button type="button" className="botao botao--primario" onClick={onFinalizar}>
          Finalizar revisão
        </button>
        <button type="button" className="botao botao--discreto" onClick={onDescartar}>
          Descartar e recomeçar
        </button>
      </div>
    </aside>
  );
}
