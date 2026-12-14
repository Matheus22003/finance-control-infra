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

Localmente, o frontend alcança o BFF por `edge-network`; BFF e serviços de domínio compartilham `services-network`. Cada banco possui sua própria rede interna de dados. Isolamento de rede não é criptografia nem substitui a proteção do host Docker.

## Ambientes e capacidades

| Ambiente | Fonte | Finalidade e limites |
|---|---|---|
| Desenvolvimento local | [docker-compose.yml](docker-compose.yml) | Constrói os repositórios vizinhos; executa três PostgreSQL e Mailpit. |
| Aplicação no ZimaOS | [compose.zimaos.yml](compose.zimaos.yml) | Imagens configuradas e conexões externas de banco; profile `public` opcional para zrok. |
| Monitoramento | [compose.observability.yml](compose.observability.yml) | Beszel, proxy do socket Docker e Uptime Kuma; separado do túnel público da aplicação. |
| Alternativa histórica OCI | [compose.oci.yml](compose.oci.yml), [Terraform](terraform/oci) | Artefatos preservados, não o caminho público atual. |

O caminho público documentado é **Vercel → zrok → Caddy → BFF**. O Compose da aplicação no ZimaOS não publica portas do host. O monitoramento possui configuração separada de endereço de escuta: seus padrões não garantem acesso somente pela LAN. Revise firewall e endereços antes de iniciar o monitoramento.

A configuração ZimaOS versionada recebe atualmente conexões externas de banco. Migrar para bancos locais exige configuração revisada, ensaio de restauração e aprovação explícita de corte. O suporte a bancos no Compose local não significa que a migração de produção esteja concluída.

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
