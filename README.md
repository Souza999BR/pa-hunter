# PA333 Bot para Discloud

Bot de Telegram em Python com cadastro aprovado por administrador, configurações
por usuário, histórico, estatísticas e estratégia de transição de números do
script enviado.

## Modos de operação

- **Simulação (padrão):** coleta resultados, calcula sinais, registra operações
  simuladas e calcula os limites. Não abre a conta nem confirma entradas.
- **Real:** somente fica disponível quando `ENABLE_REAL_OPERATIONS=true` é
  definido no ambiente do Discloud. O usuário também precisa configurar a conta
  em `/config` e iniciar com `/iniciar` ou `/automatico`.

O bot não tenta contornar CAPTCHA, bloqueios de segurança ou falhas de login.
Uma confirmação incerta não é repetida automaticamente. Confira os termos da
plataforma antes de habilitar automação real. Os resultados anteriores não
garantem resultados futuros; os limites podem ser excedidos por variação de
uma rodada ou por mudanças/atrasos da plataforma.

## Arquivos

```text
BOT/
├── main.py
├── config.py
├── database.py
├── telegram_bot.py
├── cadastro.py
├── autenticacao.py
├── administrador.py
├── estrategia.py
├── coletor_api.py
├── automacao_jogo.py
├── gestao_banca.py
├── usuarios.py
├── termos.py
├── requirements.txt
├── discloud.config
├── Dockerfile
├── database/       # bot.db é criado na primeira execução
└── logs/           # bot.log é criado na primeira execução
```

O início das operações automáticas pode ser ajustado em conversa privada com
`/ajustaconfig automatico HH:MM` (padrão `08:00`). O encerramento permanece fixo às
`23:59`; essa opção não altera o funcionamento contínuo do comando `/iniciar`.
No `/automatico`, a sessão só é aberta no horário individual configurado e
é fechada às 23:59. O agendamento permanece ativo e volta a operar no próximo
dia no horário escolhido. No `/iniciar`, a sessão funciona continuamente,
24 horas por dia, atravessando a meia-noite sem exigir novo comando. Se Stop
Win ou Stop Loss for atingido, as entradas ficam bloqueadas até 00:00; o
comando permanece ativo e retoma automaticamente no novo dia. Às 00:00 começa
um novo dia de controle: Stop Win e Stop Loss passam a ser calculados para a
nova data local. Cada usuário mantém sua própria sessão, credenciais, banca,
limites e histórico; os limites de um usuário não param os demais.

A consulta da API de resultados é feita por um único coletor compartilhado.
Para cada resultado novo, a análise normal gera um único sinal, reutilizado
por todas as sessões ativas. As entradas, resultados financeiros, Stops e
sessões continuam separados por usuário.

## Configuração no Discloud

1. Crie um bot pelo `@BotFather` e configure `TELEGRAM_BOT_TOKEN` nas variáveis
   do Discloud. Não envie o token em uma conversa com o bot.
2. Gere uma chave para criptografar as credenciais da plataforma:

   ```sh
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

   Salve o resultado em `CREDENTIALS_ENCRYPTION_KEY` no Discloud. Guarde uma
   cópia segura: sem essa chave, credenciais já gravadas não podem ser lidas.
3. Envie para o Discloud os arquivos desta pasta `BOT/` (sem o banco local).
   O `discloud.config` instala as bibliotecas Linux via APT e prepara o ambiente virtual durante o BUILD. A aplicação grava o banco e os logs em `/home/discloud`.
4. Mantenha `ENABLE_REAL_OPERATIONS=false` até terminar a configuração e testar
   a simulação. Inicie o bot sem preencher `ADMIN_IDS`, envie `/meuid` em uma
   conversa privada e configure `ADMIN_IDS` com o número exibido. Reinicie o
   app. Enquanto não há administrador, cadastros e operações administrativas
   ficam bloqueados.
5. Para permitir confirmações reais, altere `ENABLE_REAL_OPERATIONS` para
   `true` no Discloud; cada usuário ainda precisa iniciar as operações pelo
   Telegram.

Variáveis opcionais:

| Variável | Padrão | Uso |
| --- | --- | --- |
| `BOT_TIMEZONE` | `America/Sao_Paulo` | Fuso dos horários e limites diários |
| `GAME_API_URL` | endpoint PA3333 do script enviado | Leitura dos resultados |
| `GAME_LOGIN_URL` | login PA3333 do script enviado | Login quando modo real está habilitado |
| `GAME_URL` | mesa do jogo do script enviado | Página de operação |
| `RESULT_POLL_SECONDS` | `15` | Intervalo mínimo de consulta do resultado |
| `RUNNER_POLL_SECONDS` | `2` | Verificação de novos resultados e comandos de parada |
| `API_TIMEOUT_SECONDS` | `10` | Timeout do coletor |

O banco SQLite é criado em `database/bot.db` localmente e em
`/home/discloud/database/bot.db` no contêiner. O arquivo não deve ser enviado
nem substituído durante uma atualização: ele guarda cadastros e histórico.

## Comandos do usuário

- `/start` — voltar ao início
- `/cadastro` — solicitar acesso
- `/senha CODIGO` — liberar o acesso aprovado
- `/config` — configurar login, senha, banca, stop win e stop loss
- `/ajustaconfig` — alterar valores existentes
- `/iniciar` — iniciar operações agora, respeitando o horário configurado
- `/automatico` — manter o agendamento diário a partir das 08:00
- `/parar` — interromper e desligar o agendamento
- `/historico` — consultar operações do dia
- `/meusdados` — conferir valores sem revelar a senha
- `/meuid` — mostrar o ID do Telegram para configurar o primeiro administrador
- `/help` — comandos e suporte `@souza999br`

Os horários padrão são todos os dias da semana, das 08:00 às 23:59 no fuso
configurado. O agendamento permanece ativo após o stop diário e volta a
verificar a próxima janela no dia seguinte. `/parar` desliga o agendamento.

`/config` pede o login e a senha em mensagens privadas; as mensagens recebidas
são apagadas assim que possível. As credenciais são criptografadas no SQLite e
não aparecem para administradores. A senha da plataforma não é retornada em
`/meusdados`.

## Comandos administrativos

- `/admin` — painel administrativo
- `/usuarios` — listar cadastros
- `/pendentes` — cadastros aguardando aprovação
- `/aprovar ID` — aprovar e enviar código privado válido por 24 horas
- `/bloquear ID` — bloquear e parar operações
- `/desbloquear ID` — reativar o status anterior
- `/nova_senha ID` — emitir novo código de acesso
- `/remover ID CONFIRMAR` — apagar cadastro, credenciais e histórico
- `/status` — verificar bot, coletor e processos
- `/config` — conferir configurações globais
- `/config CHAVE VALOR` — alterar horários, confiança e limites padrão
- `/estatisticas` — consultar resultados agregados

Os administradores são definidos em `ADMIN_IDS`, com IDs separados por vírgula.
O bot não mostra senhas da plataforma nos comandos administrativos.

## Desenvolvimento local

```sh
cd BOT
python -m pip install -r requirements.txt
python -m playwright install --with-deps chromium
python -m unittest discover -s tests -v
python main.py
```

Defina no ambiente local os mesmos valores secretos exigidos pelo Discloud.
O `.env` não é lido pelo bot e não deve ser enviado ao repositório.

## Reset da estratégia de transições

A janela global de análise é reiniciada em horários fixos pares: 00:00,
02:00, 04:00, 06:00, 08:00, 10:00, 12:00, 14:00, 16:00, 18:00, 20:00 e
22:00, no fuso `America/Sao_Paulo`. O agendamento fica persistido no SQLite e
não depende do horário em que uma conta iniciou a operação.
Depois de cada reset, a estratégia considera somente os novos resultados
coletados após o ponto de reset, até o limite móvel de 60 resultados.

O reset não apaga `game_results`, operações, resultados financeiros, usuários
ou credenciais do banco SQLite. O histórico continua disponível para consultas
e relatórios; somente a janela usada para gerar novas previsões é reiniciada.

Parâmetros principais:
- Janela: 60 resultados.
- Número único: mínimo de 3 ocorrências e confiança mínima de 65%.
- Empate: mínimo de 2 ocorrências por líder; mantém os dois maiores números.
- Empate entre cores diferentes: não gera sinal.
- Empate da mesma cor: escolhe apenas um número pela frequência dos últimos
  10 resultados; em igualdade, escolhe o maior.
- Continuidade: no máximo 4 repetições consecutivas da mesma transição.



## Isolamento de sessões e recuperação do navegador

- Cada usuário possui sua própria instância `GameBrowser`, processo Playwright, navegador, contexto e aba. Cookies e armazenamento local não são compartilhados entre contas.
- A recuperação de uma sessão é serializada por um lock interno da instância. Uma validação e uma reconexão não podem disputar a mesma conta.
- Nenhum `storage_state`, cookie ou token é gravado em arquivo ou banco. O contexto Playwright é temporário e isolado por usuário.
- Ao detectar retorno à autenticação, o bot fecha o contexto antigo (descartando cookies e armazenamento mantidos somente em memória), abre um contexto novo e executa novamente o login com as credenciais protegidas já cadastradas.
- Falhas transitórias de rede/navegação não são tratadas automaticamente como logout. O painel precisa ser validado antes de liberar operações; enquanto estiver indisponível, nenhuma nova entrada é enviada e o ciclo tenta reconectar novamente.
- A página do jogo é validada por URL oficial e por evidências alternativas do painel (seletores de aposta ou combinação de textos AZUL/VERMELHO com contexto de jogo), não por um único seletor CSS.
- `GameResultCollector` continua em uma thread própria, iniciada no ciclo de vida do bot, e consulta/grava resultados sem depender dos navegadores das contas. Falhas pontuais da API são registradas e o loop tenta novamente.
- A janela global da estratégia permanece persistida no SQLite. Reconectar um navegador não altera o cursor nem o prazo; o reset ocorre nos limites fixos de duas horas do relógio (sempre em hora par).


## Discloud: dependências do Chromium / Playwright

Para deploy pelo runtime Python da Discloud (sem construir a imagem Docker), mantenha na raiz o `discloud.config` com `MAIN=main.py`, `VERSION=3.11`, `APT=puppeteer`, `BUILD=bash setup_discloud.sh` e `START=bash start_discloud.sh`. O pacote APT `puppeteer` instala o Chromium e as bibliotecas Linux exigidas pelo navegador, incluindo `libglib2.0-0` (necessária para fornecer `libglib-2.0.so.0`).

O `setup_discloud.sh` cria `.venv`, instala as dependências e baixa o Chromium em `/home/discloud/.cache/ms-playwright`. Antes de concluir o BUILD, ele tenta abrir e fechar o Chromium de verdade. Se uma biblioteca Linux estiver ausente, o BUILD deve falhar com o erro correspondente, em vez de deixar o bot entrar em ciclo de reinicialização. O `start_discloud.sh` repete uma pré-verificação curta e inicia `main.py` com `.venv/bin/python`, garantindo que o Playwright usado pelo bot seja o mesmo instalado no BUILD. O bot não tenta baixar Chromium durante uma operação; se o navegador não estiver instalado, encerra com erro claro. Se o log mostrar `/usr/local/bin/python` em vez de `.venv/bin/python`, a Discloud não está aplicando os comandos `BUILD`/`START` deste arquivo de configuração.

O `Dockerfile` é uma alternativa separada. Se o deploy realmente usar o Dockerfile, os logs devem refletir a imagem `python:3.12-slim` e a etapa `playwright install --with-deps chromium`; não misture o modo Docker com o runtime Python nativo. Após alterar `discloud.config`, faça um novo deploy/rebuild para que os pacotes APT sejam instalados.
