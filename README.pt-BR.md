# Finance Control · Infraestrutura

[English](README.md) | [Português (Brasil)](README.pt-BR.md)

[![CI de integração](https://github.com/Matheus22003/finance-control-infra/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Matheus22003/finance-control-infra/actions/workflows/ci.yml)

**Execute o Finance Control localmente e entenda como seus serviços se conectam, são implantados e operados.**

O Finance Control reúne finanças pessoais e despesas compartilhadas em clientes web e mobile. Este repositório fornece ambientes Docker Compose, limites de rede e ferramentas operacionais. As regras de negócio ficam nos repositórios das aplicações, não nos scripts de infraestrutura.

## Arquitetura: clientes usam o BFF

O Backend for Frontend (BFF) é a única API usada pelos clientes. Ele autentica requisições e chama os dois serviços internos de domínio. Cada serviço possui um banco PostgreSQL separado.

```mermaid
flowchart LR
    Web[Angular web] --> BFF[.NET BFF /api/v1]
    Mobile[Expo mobile] --> BFF
    BFF --> Finance[Java / Spring Finance]
    BFF --> Debt[.NET Debt]
    BFF --> BffDb[(PostgreSQL BFF)]
    Finance --> FinanceDb[(PostgreSQL Finance)]
    Debt --> DebtDb[(PostgreSQL Debt)]
    BFF --> Mail[SMTP / provedor de email]
    BFF --> AI[Mock ou provedor de IA configurado]
```

Localmente, o frontend alcança o BFF por `edge-network`; BFF e serviços de domínio compartilham `services-network`. Cada banco possui sua própria rede interna de dados. Isolamento de rede não é criptografia nem substitui a proteção do host Docker. A produção mantém atualmente os três bancos no host local ZimaOS em PostgreSQL 17.12; o Neon é preservado intacto apenas como reserva.

## Ambientes e capacidades

| Ambiente | Fonte | Finalidade e limites |
|---|---|---|
| Desenvolvimento local | [docker-compose.yml](docker-compose.yml) | Constrói os repositórios vizinhos; executa três PostgreSQL 17.10 e Mailpit v1.27.4. |
| Aplicação no ZimaOS (Compose versionado) | [compose.zimaos.yml](compose.zimaos.yml) | Imagens configuradas, variáveis parametrizadas de conexão externa de banco e profile `public` opcional para zrok; não declara containers PostgreSQL. |
| Produção no ZimaOS (estado vivo em 18/12/2026) | Host local ZimaOS; containers PostgreSQL ficam fora do `compose.zimaos.yml` versionado | Opera a custo zero de hospedagem externa com três bancos PostgreSQL 17.12 locais (`fc_bff`, `fc_finance`, `fc_debt`), Neon intacto apenas como reserva e cliente web na Vercel. |
| Monitoramento | [compose.observability.yml](compose.observability.yml) | Beszel 0.18.8, proxy do socket Docker 3.4.3-r0-ls90 (profile `agent` opcional) e Uptime Kuma 2.3.2-slim-rootless; separado do túnel público da aplicação. |
| Alternativa histórica OCI | [compose.oci.yml](compose.oci.yml), [Terraform](terraform/oci) | Artefatos preservados, não o caminho público atual. |

O caminho público documentado é **Vercel → zrok → Caddy → BFF**. O Compose da aplicação no ZimaOS não publica portas do host. O monitoramento possui configuração separada de endereço de escuta: seus padrões não garantem acesso somente pela LAN. Revise firewall e endereços antes de iniciar o monitoramento.

### Estado atual de produção (18/12/2026)

| Área | Estado verificado |
|---|---|
| Bancos | Três bancos PostgreSQL 17.12 locais no ZimaOS: `fc_bff`, `fc_finance` e `fc_debt`. A porta `5432` não é publicada no host; a manutenção de banco é feita como SQL somente leitura via `docker exec` dentro dos containers. |
| Neon | Preservado intacto apenas como reserva; não é o banco ativo de produção. |
| Web | Aplicação web Angular hospedada na Vercel, usando o caminho público Vercel → zrok → Caddy no ZimaOS → BFF. |
| Mobile | APK Android interno 1.0.1 (versionCode 6) validado em aparelho físico em 18/12/2026. Validação iOS/APNs e distribuição em loja seguem pendentes ou adiadas. |
| Custo | Custo zero de hospedagem externa no caminho atual de produção. |

O que o Compose versionado faz hoje: o [compose.zimaos.yml](compose.zimaos.yml) mantém variáveis parametrizadas de conexão de banco (`BFF_DATABASE_CONNECTION_STRING`, `FINANCE_DATABASE_JDBC_URL`, `DEBT_DATABASE_CONNECTION_STRING`) e não declara os três containers PostgreSQL. Os bancos locais ativos rodam como containers separados no ZimaOS com essas variáveis apontando para eles. A afirmação anterior de que a migração de produção ainda estava pendente é histórica; a migração está concluída no ambiente vivo.

### Versões declaradas da stack

| Componente | Versão neste repositório ou runtime verificado |
|---|---|
| Proxy reverso de borda | Caddy `2.10.2-alpine` (`compose.zimaos.yml`, `compose.oci.yml`) |
| Túnel público | OpenZiti `zrok2` `2.0.4`, `unless-stopped` no `zrok-agent` (profile `public` opcional) |
| Bancos de desenvolvimento local | PostgreSQL `17.10-alpine3.23` (`docker-compose.yml`) |
| Bancos de produção no ZimaOS | PostgreSQL `17.12` (containers vivos, não declarados no `compose.zimaos.yml`) |
| Captura local de e-mail | Mailpit `v1.27.4` (`docker-compose.yml`) |
| Monitoramento | Beszel `0.18.8`, socket proxy `3.4.3-r0-ls90`, Uptime Kuma `2.3.2-slim-rootless` (`compose.observability.yml`) |
| Runtime da CI | Node.js `26.4.0` (`.github/workflows/ci.yml`) |

## Início rápido: desenvolvimento local

Pré-requisitos: Git, Docker Engine ou Docker Desktop, Docker Compose v2 com suporte a `--wait` e os cinco repositórios lado a lado. Os builds usam os checkouts atuais; registre commits para reproduzir um resultado.

```text
workspace/
├── finance-control-frontend/
├── finance-control-bff/
├── finance-control-finance-service/
├── finance-control-debt-service/
└── finance-control-infra/
```

Dentro de `finance-control-infra`, crie `.env` apenas se ele ainda não existir:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose config --quiet
docker compose up --build --detach --wait
```

A configuração de exemplo é exclusiva para desenvolvimento local. Nunca reutilize suas credenciais publicamente nem versione arquivos `.env` reais. A IA local começa em `Mock`, sem chave de provedor. Use as contas do seed local configurado; elas não são credenciais da demonstração pública.

| Endpoint local | URL |
|---|---|
| Aplicação web | http://localhost:4200 |
| Saúde do frontend | http://localhost:4200/health |
| Saúde do BFF | http://localhost:8080/health |
| Caixa Mailpit | http://localhost:8025 |

As portas podem ser substituídas no arquivo local de ambiente. Finance, Debt e bancos não publicam portas no host. Uma resposta de saúde comprova disponibilidade, não autenticação nem resultados financeiros corretos.

```powershell
docker compose ps
docker compose logs --tail 100 bff finance-service debt-service
```

Para encerrar o ambiente local sem apagar dados:

```powershell
docker compose down
```

Não acrescente `--volumes` em manutenção normal: ele apaga dados persistidos do projeto, incluindo volumes dos bancos e e-mails locais. Revise logs antes de compartilhá-los; nunca publique tokens, conexões de banco nem dados financeiros.

## Testes e integração contínua

O [workflow de CI](.github/workflows/ci.yml) verifica sintaxe shell e configuração Compose, constrói e inicia a aplicação integrada, confere a saúde de frontend/BFF e executa a suíte Playwright do frontend. Em falhas, publica diagnósticos do navegador e imprime logs Compose. A limpeza apaga os volumes descartáveis do ambiente de CI.

Por padrão, a CI busca as branches `develop` dos repositórios vizinhos; execuções manuais permitem escolher suas referências. Uma execução verde valida aqueles commits selecionados, não todas as combinações de branches nem o ambiente público.

Para executar a suíte isolada de navegador localmente, no repositório do frontend:

```powershell
npm ci --ignore-scripts
npm exec playwright install chromium
npm run test:e2e:isolated
```

O executor do frontend administra um projeto Compose separado e dados temporários. Inspecione sua configuração antes de mudar portas ou apontar para outro ambiente. Nunca direcione fixtures destrutivas de testes à produção.

## Implantação, dados e recuperação

- **Imagens:** os repositórios das aplicações publicam no GHCR. Prefira digest imutável para uma versão revisada; uma tag de branch pode mudar. Publicação não é implantação nem qualificação da release completa.
- **Atualizações:** [auto-update.sh](deploy/zimaos/auto-update.sh) bloqueia concorrência, compara três imagens atuais/candidatas, verifica saúde, tenta reverter imagens em falhas e coloca a combinação defeituosa em quarentena. Mantenha candidatos não aprovados fora dos arquivos ativos de ambiente: a automação pode aplicar alterações de configuração.
- **Migrações:** Finance usa Flyway; BFF e Debt usam migrations do Entity Framework Core. A inicialização pode alterar o schema. Voltar uma imagem não reverte alterações de banco nem comprova compatibilidade de migrações.
- **Backups:** [backup.sh](deploy/zimaos/backup.sh) oferece dumps de banco, arquivos de volumes, checksums, retenção e restauração descartável. Teste a implementação versionada contra o banco de origem e as redes Docker reais. Uma marca de restauração sozinha não prova igualdade de todas as linhas; confira o verificador e as evidências.
- **Durabilidade:** backups no mesmo host/disco não cobrem perda física da máquina. Cópias independentes e metas de tempo de recuperação/perda de dados exigem projeto e ensaio próprios. Não há promessa de alta disponibilidade, recuperação por horário ou ausência de indisponibilidade.
- **Administração:** [o helper Windows](tools/Invoke-ZimaOsFinanceControl.ps1) oferece operações SSH predefinidas. A configuração de acesso armazena credenciais locais fora do Git. Leia cada ação antes do uso: implantação, sincronização e backup podem alterar o host ou pausar o monitoramento.

### Comportamento confirmado do túnel zrok (18/12/2026)

Em ensaio controlado no host ZimaOS ativo, com os sete containers locais de produção permanecendo no ar:

- `restart: unless-stopped` reiniciou automaticamente o container `zrok-agent` após morte abrupta do processo interno (`kill -9` no PID 1 do container): o container voltou a `running` em `0,272 s`, com novo PID e `RestartCount=1`, e ficou saudável em `6,08 s`, sem `docker start` ou `docker restart`.
- `docker kill --signal=SIGKILL` no container é tratado pelo Docker como parada manual (`hasBeenManuallyStopped=true`); neste host não acionou o reinício automático do `unless-stopped`, então a recuperação nesse caso exigiu `docker start` manual.
- Um `SIGKILL` abrupto deixa uma reserva de share público órfã no ambiente zrok. O container reiniciado fica saudável, mas o compartilhamento falha com `409 shareConflict` até o share antigo ser removido com `zrok2 delete share <share_id>` dentro do container; o agente então recria o share na próxima tentativa automática. No ensaio, a rota HTTPS pública voltou a responder `401` (esperado sem credenciais) cerca de `43,8 s` após o kill, depois da remoção do share órfão em `+4,6 s`.
- Um reboot físico completo do host ou reinício do `dockerd` não foi exercitado. Com `LiveRestoreEnabled=false`, reiniciar o daemon Docker interromperia brevemente todos os containers; espera-se que `systemd` mais `unless-stopped` os recuperem, mas a verificação em campo segue pendente de uma janela de manutenção.

Os procedimentos detalhados do README anterior estão preservados na [referência operacional em português](OPERATIONS.pt-BR.md). Esse guia é contexto histórico, não confirmação de que todos os procedimentos correspondam ao host atual. Confira scripts e plano de release vigente antes de executar.

## Decisões de engenharia e trade-offs

| Decisão | Benefício | Custo ou limite |
|---|---|---|
| API BFF-first | Autenticação e contratos dos clientes centralizados. | Clientes dependem da disponibilidade do BFF. |
| Banco por serviço | Propriedade explícita e menor alcance de acesso aos dados. | Migrações, backups e consistência entre serviços separados. |
| Docker Compose | Ambiente local e implantação de host único inspecionáveis. | Um host único não é alta disponibilidade. |
| Túnel público de saída | Não exige redirecionar portas da aplicação no roteador. | O acesso público também depende do túnel e do proxy anterior. |
| Reversão de imagens por saúde | Resposta automatizada a falhas de inicialização. | Não desfaz schema nem substitui smoke funcional. |

## Mapa do projeto

| Repositório | Responsabilidade |
|---|---|
| [Frontend](https://github.com/Matheus22003/finance-control-frontend) | Cliente web Angular. |
| [Mobile](https://github.com/Matheus22003/finance-control-mobile) | Cliente React Native / Expo. |
| [BFF](https://github.com/Matheus22003/finance-control-bff) | API pública, autenticação e agregação. |
| [Finance](https://github.com/Matheus22003/finance-control-finance-service) | Domínio financeiro pessoal. |
| [Debt](https://github.com/Matheus22003/finance-control-debt-service) | Despesas compartilhadas, pessoas e liquidações. |
| [Infraestrutura](https://github.com/Matheus22003/finance-control-infra) | Ambientes, redes e ferramentas operacionais. |
| [Documentação](https://github.com/Matheus22003/finance-control-docs) | Arquitetura, contratos, runbooks e registros de release. |

Consulte a [aplicação web](https://finance-control-frontend-gamma.vercel.app) para conhecer o produto. Disponibilidade e políticas de acesso podem mudar; não há conta pública nem garantia de disponibilidade fornecida aqui. Para operação, comece pelo [manual](https://github.com/Matheus22003/finance-control-docs/blob/main/operations/operations-handbook.md).

## Contrato da documentação

Mantenha este arquivo e `README.md` sincronizados no mesmo PR. Confira comandos e links nas fontes, diferencie planos de comportamento entregue e nunca inclua detalhes privados de implantação. A revisão designada pelo projeto deve aprovar a documentação antes do merge; CI verde sozinha não é aprovação editorial.
