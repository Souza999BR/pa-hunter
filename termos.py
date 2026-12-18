"""Bot command copy and short operating-risk disclosure."""

USER_HELP = """Comandos do usuário

/start — Voltar ao início
/cadastro — Solicitar cadastro e aguardar aprovação
/senha CODIGO — Liberar acesso usando o código recebido
/config — Configurar login, senha, banca, limites e martingale
/ajustaconfig — Alterar configurações existentes, inclusive martingale
/ajustaconfig automatico HH:MM — Alterar o início automático diário
/iniciar — Iniciar operações agora, respeitando o horário
/automatico — Ativar operação diária a partir das 08:00
/parar — Parar as operações
/historico — Ver operações de hoje
/meusdados — Exibir suas configurações protegidas
/meuid — Exibir seu ID para a configuração inicial
/help — Ver comandos e suporte

No modo automático, a sessão da plataforma só abre no início da janela e fecha
fora do horário permitido.

O bot usa uma estratégia baseada em transições de resultados passados. Isso
não prevê resultados com garantia nem elimina o risco de perda. O modo real
fica desativado por padrão; quando estiver desligado, o bot apenas simula e
registra sinais. Use o bot somente em conversa privada."""

ADMIN_HELP = """Painel administrativo

/admin — Abrir este painel
/usuarios — Listar usuários cadastrados
/pendentes — Ver cadastros aguardando aprovação
/aprovar ID — Aprovar cadastro e emitir código de acesso
/bloquear ID — Bloquear acesso e parar operações
/desbloquear ID — Reativar acesso
/nova_senha ID — Emitir novo código de acesso
/remover ID CONFIRMAR — Remover cadastro e histórico
/status — Ver funcionamento do bot
/config — Ver configurações administrativas
/config CHAVE VALOR — Alterar configuração do sistema
/estatisticas — Consultar resultados gerais

Configurações administrativas: default_stop_win, default_stop_loss,
confidence, start_time e end_time."""

SUPPORT = "Suporte: @souza999br"

RISK_NOTICE = (
    "Aviso: resultados passados não garantem resultados futuros. Stop win e "
    "stop loss são limites operacionais, não garantias contra perdas. "
    "O martingale pode aumentar o valor da próxima entrada e não garante recuperar "
    "uma perda. "
    "A automação real só funciona quando habilitada no ambiente do Discloud "
    "e iniciada pelo usuário."
)
