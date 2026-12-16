# Checklist de promoção do runtime

Este documento é o contrato operacional proposto para futuras promoções conjuntas
de BFF, Finance Service e Debt Service no ZimaOS. Ele complementa o executor e não
é uma autorização para executar a promoção atual.

## Fonte única

Cada execução usa um manifesto sem segredos em um diretório root-only dedicado:

```text
/DATA/.finance-control-release/<release-id>/promotion-manifest.json
```

O manifesto fixa:

- três digests de ida e três digests de retorno;
- hashes do `.env.zimaos`, `compose.zimaos.yml` e `deploy/zimaos/Caddyfile`;
- `linux/amd64`, projeto Compose e redes esperadas;
- política de contenção do worker e GETs permitidos;
- timestamp/identidade do backup aceito;
- nomes dos relatórios de evidência.

Tags como `:main` ou `:develop` não são entradas válidas para uma promoção.

## Checklist automatizado

O comando de preflight deve produzir um relatório sanitizado com `PASS` ou `NO-GO`
para cada linha. Ausência de observação é `NO-GO`.

- [ ] **Endereço:** nome DNS local e reserva DHCP resolvem; SSH e host key foram
  verificados; nenhum endereço foi inferido de uma execução anterior.
- [ ] **Acesso:** diretório temporário de upload existe, é gravável somente no
  momento necessário e é removido após checksum; nenhum segredo aparece na saída.
- [ ] **Caminho confiável:** todos os ancestrais do staging são root-owned,
  regulares/diretórios esperados, sem symlink e sem escrita por grupo/outros.
- [ ] **Staging completo:** `.env.zimaos`, Compose e Caddyfile existem, seus hashes
  coincidem com o manifesto e o bind do Caddy é read-only.
- [ ] **Compose:** `docker compose config --quiet` passa usando a cópia protegida;
  não há dependências implícitas, portas de aplicação ou mounts inesperados.
- [ ] **Imagens:** os seis digests existem, são `linux/amd64` e estão no mapa fixo;
  nenhum pull/recreate é permitido durante o preflight.
- [ ] **Backup:** `verified=true`, checksums e bytes conferem, markers pertencem ao
  mesmo timestamp e os três bancos têm `restore_integrity=ok`.
- [ ] **Roundtrip isolado:** baseline → candidatos → baseline passa pelo mesmo
  executor, com health, GETs allowlisted, IDs/mounts e dados preservados.
- [ ] **Worker:** BFF continua funcional; claim, lease, contador, status,
  `NextAttemptAt`, `DeliveredAt`, `IsActive` e demais colunas da outbox não mudam
  antes/depois de restart; nenhuma entrega é aceita.
- [ ] **Operação:** lock exclusivo, checkpoint, rollback e heartbeat da tarefa
  estão ativos; o relatório indica `production_changed=false` antes da janela.

## Executor restrito reutilizável

Interface desejada, limitada ao manifesto:

```text
finance-control-admin preflight --release <release-id>
finance-control-admin promote  --release <release-id>
finance-control-admin verify   --release <release-id>
finance-control-admin rollback --release <release-id>
finance-control-admin resume   --release <release-id>
```

O executor deve:

1. resolver o release apenas dentro do diretório root-only;
2. revalidar hashes, arquitetura e seis digests antes de cada ação;
3. alterar somente os três serviços de aplicação;
4. preservar redes, volumes, dependências e bancos;
5. gravar estado atômico antes/depois e aceitar retomada idempotente;
6. recusar tags, caminhos livres, Compose alternativo e ações fora do manifesto;
7. parar e devolver `NO-GO` em qualquer divergência.

O dispatcher atualmente instalado, que cobre status, timers e stop/start de
writers, não fecha este contrato de promoção/rollback.

## Ordem da janela

```mermaid
sequenceDiagram
    participant C as Coordenador
    participant P as Preflight
    participant E as Executor restrito
    participant Q as Qualidade/Backend
    participant R as Runtime
    C->>P: validar manifesto e ambiente
    P-->>C: evidência por gate
    C->>Q: revisão independente
    Q-->>C: PASS ou NO-GO
    C->>E: promote pelo release_id
    E->>R: trocar somente os 3 serviços
    E-->>C: digests, health e checkpoint
    C->>E: verify com GETs allowlisted
    C->>E: rollback se verify falhar
```

## Resultado esperado

**PASS:** todos os gates têm evidência verificável, os três serviços estão nos
digests candidatos, o smoke de leitura autenticado passa, a outbox permanece
invariável sob a barreira e o rollback para os três digests capturados está pronto.

**NO-GO:** qualquer hash ausente/diferente, endereço instável, backup incompleto,
barreira que derrube o serviço ou permita claim, executor divergente do staging,
recurso recriado, tarefa sem checkpoint ou evidência contraditória. Nenhuma promoção
parcial é permitida.

## Testes do executor antes de uso

- [ ] modo somente leitura não altera produção;
- [ ] manifesto inválido é recusado sem Compose;
- [ ] hash alterado é recusado;
- [ ] caminho com ancestral gravável é recusado;
- [ ] imagem/tag não listada é recusada;
- [ ] interrupção em cada etapa permite `resume` sem duplicar efeitos;
- [ ] falha de health dispara rollback conjunto;
- [ ] restart durante a barreira mantém o BFF funcional e a outbox invariável;
- [ ] relatório sanitizado não contém segredos ou payloads.

Até esses testes e o preflight completo passarem, não executar `promote` em host
produtivo.

## Gate Web e smoke sem efeitos indiretos

Complemento proposto em 16/12/2026, no mesmo relatório/checklist da release:

- [ ] Vincular commit/CI/deployment/bundle Web ao manifesto e verificar os hashes
  dos estáticos; não usar esse PASS como prova dos digests backend observados.
- [ ] Integração isolada resolve os três digests exatos do manifesto, não os
  defaults `develop` da CI Web; guardar as referências efetivamente usadas.
- [ ] Smoke mínimo pós-troca usa JWT efêmero em memória e somente `/health`,
  `GET /api/v1/finance/recurring-transactions`, `GET /api/v1/debts/summary` e,
  opcionalmente, `GET /api/v1/finance/goals`. Não abrir o Angular autenticado
  durante a contenção: suas chamadas automáticas podem materializar dados.
- [ ] Dashboard, summaries gerais, trends e budget estão fora do smoke mínimo.
  Cadastro/login/refresh não são classificados como operações sem escrita.
- [ ] Regressão de sessão multiaba/navegação é uma fase separada, após liberação
  dos fluxos com possíveis escritas; registrar bundle/service worker de cada aba.
- [ ] Evidência sanitizada registra fase, horário UTC, release, versões e método/
  rota/status, sem JWT, cookies, storage state ou payload financeiro.

Fundamentos: `finance-control-docs/operations/promotion-retrospective-2026-12-15.md`,
seção “Contribuição Web Angular”. Este adendo é documental, não implementação nem
evidência de smoke executado.

## Gate Backend: consumidores, inicialização e retomada

Complemento documental proposto em 16/12/2026, sem novo executor ou pausa implementados:

- [ ] Registrar o ambiente efetivo, inicializadores, migrations e jobs dos três
  digests; não usar `Testing` nem skip-init como prova de ativação normal.
- [ ] Separar saúde do processo, disponibilidade das dependências e GETs autenticados;
  `/health` do BFF isoladamente não comprova conectividade com seu banco.
- [ ] Provar ausência de novas capturas e término/reconciliação das operações em voo
  antes do aceite da pausa; comparar outbox completa e receptor sintético após restart.
- [ ] Reabertura do consumidor é etapa explícita registrada. Rollback/limpeza não
  podem liberar envio implicitamente; não resetar tentativas ou leases.
- [ ] Se uma pausa nativa exigir nova imagem BFF, atualizar digest e requalificar
  o conjunto e a abrangência da aprovação; r4 não qualifica esse novo binário.
- [ ] Validar compatibilidade de schema de ida/retorno. Reverter imagem não desfaz
  migration, escrita ou entrega já aceita pelo provedor.
- [ ] Preflight somente leitura não faz pull, fixtures, restart ou deploy; preparo
  e ensaio são fases separadas, com seus próprios efeitos e checkpoints.
- [ ] Gate alterado por drift de manifesto, configuração, executor ou barreira é
  invalidado. Reutilizar evidências válidas sem repetir backup/restore cegamente.
- [ ] Checkpoint de tarefa bloqueada tem responsável, dependência e próxima ação;
  retomar só após reconciliar efeitos. Não retomar cancelamento explícito do usuário.

Fundamentos: seção “Contribuição Backend” em
`finance-control-docs/operations/promotion-retrospective-2026-12-15.md`.

