# Promoção conjunta do Finance Control: retrospectiva e fluxo proposto

**Data:** 16/12/2026  
**Escopo:** promoção conjunta do BFF, Finance e Debt.  
**Estado:** preflight **NO-GO**. Nenhuma promoção de runtime foi executada nesta rodada. Este documento descreve aprendizados e mudanças propostas; não declara automações propostas como implementadas.

## Retrospectiva

| Aprendizado observado | Prevenção para o próximo ciclo |
|---|---|
| O IP LAN usado no SSH deixou de responder após queda/reinício. | Usar DNS local estável e reserva DHCP aprovada. Validar resolução, rota, porta SSH e identidade known_hosts; registrar o lease se for necessário usar IP. Nenhuma alteração de rede/DHCP automática. |
| O destino remoto /home/jonas do instalador não existia. | Descobrir e verificar o diretório temporário remoto antes do upload; transferir para caminho confirmado, conferir bytes e SHA256 antes da execução e nunca incluir segredo em argumento/log. |
| A validação dos ancestrais rejeitou /DATA/AppData por permissões permissivas. | Manter a recusa. Capturar e executar apenas em árvore root-only protegida; validar owner, modo, symlinks e todos os ancestrais antes de ler ou alterar configuração. |
| O staging inicial omitiu o Caddyfile referenciado por bind no Compose. | Gerar inventário a partir dos binds/configuração renderizada; exigir cópia e hash de cada dependência, bind read-only e compose config --quiet no staging completo. Ausência/divergência = NO-GO. |
| O BFF não oferece pausa nativa do worker de outbox em Production. A prova disponível isolou o BFF do banco e pulou inicialização, portanto não comprovou leituras funcionais com worker pausado. | Backend deve implementar controle pré-claim, fail-closed e persistente após restart. Testar BFF funcional, GETs permitidos, zero claim/entrega aceita e outbox idêntica em todas as colunas antes/depois/restart. Bloquear SMTP sozinho é insuficiente. |
| Dispatcher e staging apontavam para raízes diferentes; staging ainda continha Debt :develop. | Colocar manifesto e executor na mesma árvore protegida; fixar os três digests candidatos e os três de retorno. Ensaio e produção devem usar exatamente o mesmo executor e manifesto, sem tags móveis. |
| Tarefas foram canceladas ou morreram quando a fila ficou vazia. | Manter tarefa-raiz até todos os gates PASS ou transferência explícita. Estado BLOCKED deve manter dono, evidência e próximo passo; fila vazia, troca de sessão ou compactação não encerram trabalho. |

## Fluxo padrão proposto

1. **Manifesto imutável:** commits/digests de BFF, Finance e Debt e digests exatos de retorno; Compose e hashes de todos os arquivos referenciados; plataforma qualificada, dependências, política de smoke e ID/escopo da aprovação. Segredos ficam no host e não entram no manifesto compartilhável. Qualquer mudança invalida as evidências anteriores.
2. **Preflight somente leitura:** um comando verifica host/identidade, staging root-only e ancestrais, hashes, Compose renderizado, imagens/arquitetura, health, redes, dependências, volumes/mounts, timers/jobs, backup e controles do worker. Gera JSON sanitizado com timestamp, versão do verificador, PASS/NO-GO/BLOCKED por gate e motivo. Não puxa imagens, reinicia serviços, altera rede/timers, nem consulta ou escreve dados financeiros.
3. **Barreira do worker:** demonstrar em ambiente descartável BFF saudável e GETs permitidos durante pausa; nenhum claim/mutação ou envio; ausência de entrega aceita; pausa persiste após restart; todas as colunas da outbox permanecem idênticas. Backend revisa a implementação e QA confere evidência.
4. **Executor restrito:** root-only, ações fixas promote/rollback, sem shell/argumento arbitrário, lock exclusivo, verificação de owner/modo/symlink/hashes, baseline exato e journal sanitizado. Opera somente os três serviços por digest, preserva bancos/redes/volumes/dependências e retorna aos três digests baseline em erro. Ensaiar ida/volta com cópia descartável usando o mesmo executor e pacote.
5. **Revisão e execução:** QA/Backend revisam evidências e executor. Infra repete preflight imediatamente antes da janela. Com todos os gates PASS, executar a promoção já autorizada, manter barreira ativa e rollback pronto, conferir health individual e smoke allowlisted. Qualquer digest, health, smoke, fila ou dependência inesperados aciona rollback e verificação do retorno.
6. **Continuidade:** uma tarefa-raiz registra gate, responsável, evidência e próxima ação. Bloqueios permanecem abertos; retries só retomam o que ainda falta depois de conferir efeitos anteriores.

### Smoke permitido

Somente GET /health, /api/v1/finance/recurring-transactions, /api/v1/debts/summary e, opcionalmente, /api/v1/finance/goals. JWT efêmero fica apenas em memória. Não usar dashboard, summary geral, trends ou budget para este gate.

## Critérios de decisão

| Gate | PASS | NO-GO / BLOCKED |
|---|---|---|
| Aprovação/manifesto | Escopo autorizado, seis digests fixos, hashes e plataforma conferidos | Aprovação inválida, tag móvel ou divergência |
| Host/staging | Host autenticado; árvore protegida íntegra; Compose válido no staging completo | Host não autenticado, ancestral inseguro, bind ausente ou hash divergente |
| Backup | Evidência vigente cobre os três bancos e escopo declarado | Integridade/restore/checksum/marker ausente ou escopo ambíguo |
| Worker/outbox | BFF funcional sob pausa fail-closed; zero claim/entrega; fila idêntica após restart | BFF indisponível, cobertura incompleta, mutação ou prova ausente |
| Executor/retorno | Ida e volta qualificadas pelo mesmo executor; dependências/volumes preservados | Raiz divergente, argumento livre, retorno não exato ou dependência recriada |
| Health/smoke | Health e GETs permitidos esperados; digests observados conferem | Qualquer resposta/digest inesperado ou evidência incompleta |
| Decisão final | Todos os gates PASS e revisão independente registrada | FAIL, UNKNOWN, NOT RUN ou falta de revisão = NO-GO |

Não existe PASS parcial para promoção. O PASS do staging, backup ou ensaio r4 vale somente no escopo comprovado. O r4 passou isoladamente, mas a barreira que desconectou o BFF do banco não qualifica ativação funcional; executor protegido e barreira continuam bloqueando produção.

## Próximos responsáveis

- **Backend:** implementar/revisar pausa pré-claim funcional, fail-closed e persistente; provar invariância completa da outbox e zero entrega aceita.
- **Infra:** entregar executor e manifesto root-only no staging protegido, com seis digests fixos; ensaiar ida/retorno e preflight integrado em ambiente descartável.
- **QA/Qualidade:** revisar independentemente os artefatos e emitir decisão por gate.
- **Coordenação:** manter tarefa-raiz aberta como bloqueada até PASS ou transferência explícita.

A estabilidade de endereço requer proposta DNS/reserva DHCP; nenhuma configuração de rede foi alterada por esta retrospectiva. Não inclua credenciais, tokens, senhas, connection strings ou payloads financeiros neste documento ou em evidências compartilháveis.
