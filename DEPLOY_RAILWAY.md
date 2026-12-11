# Deploy no Railway — passo a passo

## Antes de começar
Você vai precisar de:
1. Conta no GitHub (grátis)
2. Conta no Railway (grátis para começar, entra com o GitHub)
3. Token do bot do Discord (veja o README.md)

> Nunca suba o arquivo `.env` com o token para o GitHub. Ele já está no `.gitignore`.

## 1. Subir o código para o GitHub
1. No GitHub, crie um repositório novo chamado `discord-welcome-bot` (pode ser privado)
2. Suba todos os arquivos desta pasta, **exceto o `.env`**
   - Jeito fácil: na página do repositório, clique em `Add file > Upload files` e arraste os arquivos
   - Ou pelo terminal: `git init`, `git add .`, `git commit -m "bot boas-vindas"`, `git push`

## 2. Criar o projeto no Railway
1. Acesse https://railway.app → **Login with GitHub**
2. Clique em **New Project > Deploy from GitHub repo**
3. Escolha o repositório `discord-welcome-bot`
4. O Railway detecta que é Python e instala o `requirements.txt` sozinho

## 3. Configurar as variáveis
1. No projeto, clique no serviço criado
2. Vá em **Variables** → **+ New Variable** e adicione:
   - `DISCORD_TOKEN` = o token copiado do Discord Developer Portal
   - `WELCOME_CHANNEL_NAME` = `boas-vindas`
   - `SEND_DM` = `true`
   - `WELCOME_CHANNEL_ID` = (opcional, só se quiser fixar o canal pelo ID)
3. Clique em **Deploy** / aguarde o redeploy automático

## 4. Confirmar que está no ar
1. Vá em **Deployments** → clique no deploy atual → **View Logs**
2. Você deve ver:
   ```
   ✅ Bot online como NomeDoBot#1234
   Servidores: 1
   ```
3. Se aparecer erro de token, confira se o `DISCORD_TOKEN` foi colado sem espaços e se o **Server Members Intent** está ativado no portal do Discord.

## 5. Testar no servidor
- Peça para alguém entrar no servidor, ou
- Digite `/boas-vindas` em qualquer canal — o bot responde só para você com a prévia

## Custos
O Railway tem um período de teste gratuito (cerca de US$ 5 em créditos). Um bot pequeno como este consome bem pouco, mas acompanhe em **Usage** no painel. Se os créditos acabarem, o bot para até você adicionar um plano.
