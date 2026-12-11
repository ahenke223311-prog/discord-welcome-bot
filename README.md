# Bot de Boas-Vindas para Discord

Bot simples em Python que dá boas-vindas a quem entra no servidor:
mensagem com embed no canal + DM opcional.

## O que ele faz

- Quando alguém entra, manda um embed em `#boas-vindas` (ou no canal do ID configurado)
- Mostra avatar, número do membro e data de criação da conta
- Envia uma DM de boas-vindas (dá pra desligar com `SEND_DM=false`)
- `/boas-vindas` — testa a mensagem só pra você
- `!teste-boas-vindas` — testa a mensagem no canal atual

## 1. Criar o bot no Discord

1. Acesse https://discord.com/developers/applications → **New Application** → dê um nome
2. No menu **Bot** → **Reset Token** → copie o token (ele só aparece uma vez)
3. Ainda em **Bot**, em **Privileged Gateway Intents**, ative **SERVER MEMBERS INTENT** — sem isso o bot não detecta quem entra
4. Em **OAuth2 → URL Generator**, marque:
   - Scopes: `bot` e `applications.commands`
   - Bot Permissions: `View Channel`, `Send Messages`, `Embed Links`, `Read Message History`
5. Abra a URL gerada e adicione o bot no seu servidor

## 2. Rodar

```bash
cd discord-welcome-bot
cp .env.example .env
# edite o .env e cole o DISCORD_TOKEN

pip install -r requirements.txt
python bot.py
```

Se aparecer `Bot online como ...`, está funcionando.

## 3. Personalizar

Edite o `.env`:

- `WELCOME_CHANNEL_ID` — clique com o botão direito no canal → Copiar ID do Canal (precisa ativar o Modo Desenvolvedor no Discord)
- `WELCOME_MESSAGE` — pode usar `{member}`, `{user}` e `{server}`
- `SEND_DM=false` — para não mandar DM

Ou edite direto o `bot.py` na função `make_welcome_embed()` para mudar cor, título e campos.

## 4. Deixar online 24h

O bot só funciona enquanto o `python bot.py` estiver rodando. Para deixar sempre online, hospede em um serviço como Railway, Render, Replit ou um VPS, com as mesmas variáveis do `.env`.

## Arquivos

- `bot.py` — o bot
- `requirements.txt` — dependências
- `.env.example` — modelo de configuração
