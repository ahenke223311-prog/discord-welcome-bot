import asyncio
import io
import re
from datetime import datetime, timezone, timedelta, date
import unicodedata
import os
import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv
import yt_dlp
import imageio_ffmpeg

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
WELCOME_CHANNEL_ID = os.getenv("WELCOME_CHANNEL_ID")  # ex: 123456789012345678
WELCOME_CHANNEL_NAME = os.getenv("WELCOME_CHANNEL_NAME", "boas-vindas")
WELCOME_MESSAGE = os.getenv(
    "WELCOME_MESSAGE",
    "Seja muito bem-vindo(a) ao servidor, {member}! 🎉\n\n"
    "Dá uma olhada nas regras e se apresenta pra gente. "
    "Se precisar de ajuda, é só chamar a moderação."
)
SEND_DM = os.getenv("SEND_DM", "true").lower() == "true"
AUTO_ROLE_NAME = os.getenv("AUTO_ROLE_NAME", "Visitante")
_PADRAO_STAFF = ["Adm", "Líder", "Gerente", "Gerente de Farme", "Recrutador"]
_STAFF_ENV = [n.strip() for n in os.getenv("STAFF_ROLE_NAMES", "").split(",") if n.strip()]
STAFF_ROLE_NAMES = []
for _nome in [n for n in _STAFF_ENV if n.strip().lower() != "elite"] + _PADRAO_STAFF:
    _chave = "".join(c for c in unicodedata.normalize("NFD", _nome) if unicodedata.category(c) != "Mn").strip().lower()
    if _chave not in {"".join(c for c in unicodedata.normalize("NFD", n) if unicodedata.category(c) != "Mn").strip().lower() for n in STAFF_ROLE_NAMES}:
        STAFF_ROLE_NAMES.append(_nome)

intents = discord.Intents.default()
intents.members = True  # obrigatório: ative "Server Members Intent" no portal
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)



def _normalizar(nome: str):
    """Deixa o nome minúsculo e sem acento, para 'Líder' valer igual a 'lider' ou 'LIDER'."""
    sem_acento = "".join(
        c for c in unicodedata.normalize("NFD", nome) if unicodedata.category(c) != "Mn")
    return sem_acento.strip().lower()



def _achar_cargo(guild, nome):
    """Acha um cargo ignorando maiúscula/minúscula, acento e variação de nome.

    Primeiro procura o nome exato (sem acento/maiúscula). Isso evita confundir
    "Gerente" com "Gerente de Farme": sem essa ordem, a busca por um deles
    podia devolver o outro, dependendo da posição dos cargos no servidor.
    Só se não houver nome exato é que aceita um cargo cujo nome contém o
    nome procurado (ex.: "👑 Líder" para "Líder").
    """
    alvo = _normalizar(nome)
    for cargo in guild.roles:
        if _normalizar(cargo.name) == alvo:
            return cargo
    for cargo in guild.roles:
        if alvo in _normalizar(cargo.name):
            return cargo
    return None


def _eh_adm(member):
    """True se a pessoa tem o cargo ADM. Adm pode usar qualquer comando
    em qualquer canal, sem o bloqueio de canal certo."""
    for cargo in getattr(member, "roles", []):
        nome = "".join(c for c in _normalizar(cargo.name) if c.isalnum())
        if nome in ("adm", "administrador"):
            return True
    return False


def is_ticket_staff(member: discord.Member):
    """True se a pessoa tem um dos cargos que atendem ticket, ou pode gerenciar cargos."""
    if member.guild_permissions.manage_roles:
        return True
    staff = {_normalizar(n) for n in STAFF_ROLE_NAMES}
    member_roles = {_normalizar(r.name) for r in member.roles}
    if member_roles & staff:
        return True
    # Aceita variação de maiúscula/minúscula, acento e nome parecido (ex: "recrutadores")
    for cargo in member_roles:
        for nome in staff:
            if nome in cargo or cargo in nome:
                return True
    return False


def get_welcome_channel(guild: discord.Guild):
    """Acha o canal de boas-vindas pelo ID, ou pelo nome, ou o 1º canal de texto."""
    if WELCOME_CHANNEL_ID:
        try:
            channel = bot.get_channel(int(WELCOME_CHANNEL_ID))
            if channel:
                return channel
        except ValueError:
            print(f"WELCOME_CHANNEL_ID inválido: {WELCOME_CHANNEL_ID}")

    channel = discord.utils.get(guild.text_channels, name=WELCOME_CHANNEL_NAME)
    if channel:
        return channel

    # fallback: tenta nomes comuns
    for name in ["welcome", "bem-vindo", "geral", "general"]:
        channel = discord.utils.get(guild.text_channels, name=name)
        if channel:
            return channel

    return guild.text_channels[0] if guild.text_channels else None


def make_welcome_embed(member: discord.Member):
    embed = discord.Embed(
        title=f"👋 Bem-vindo(a) ao {member.guild.name}!",
        description=WELCOME_MESSAGE.format(member=member.mention, user=member.name, server=member.guild.name),
        color=discord.Color.blurple(),
    )
    if member.avatar:
        embed.set_thumbnail(url=member.avatar.url)
    embed.add_field(name="Membro nº", value=str(member.guild.member_count), inline=True)
    embed.add_field(name="Conta criada em", value=member.created_at.strftime("%d/%m/%Y"), inline=True)
    embed.set_footer(text=f"ID: {member.id}")
    return embed




async def _garantir_cargos_equipe():
    """Cria os cargos da equipe do ticket se não existirem no servidor."""
    for guild in bot.guilds:
        for nome in STAFF_ROLE_NAMES:
            try:
                if _achar_cargo(guild, nome) is None:
                    await guild.create_role(name=nome, reason="Cargo da equipe do ticket")
                    print(f"Cargo criado: {nome} em {guild.name}")
            except Exception as e:
                print(f"Não consegui criar o cargo {nome}: {e}")


async def _arrumar_tickets_antigos():
    """Arruma tickets antigos e de ausência: só quem abriu e a equipe
    do ticket veem e atendem. Quem não tem cargo da equipe não atende."""
    for guild in bot.guilds:
        cargos_equipe = set()
        for nome in STAFF_ROLE_NAMES:
            cargo = _achar_cargo(guild, nome)
            if cargo:
                cargos_equipe.add(cargo.id)
        for canal in guild.text_channels:
            if not ("ticket-" in canal.name or canal.name.startswith("ausencia-")):
                continue
            try:
                overwrites = dict(canal.overwrites)
                mudou = False
                # Tira o acesso de qualquer cargo que não seja da equipe
                for alvo in list(overwrites):
                    if isinstance(alvo, discord.Role) and not alvo.is_default() \
                            and alvo.id not in cargos_equipe:
                        del overwrites[alvo]
                        mudou = True
                # Todo mundo bloqueado
                atual_todos = overwrites.get(guild.default_role)
                if not atual_todos or atual_todos.read_messages is not False:
                    overwrites[guild.default_role] = discord.PermissionOverwrite(
                        read_messages=False, send_messages=False,
                        read_message_history=False, add_reactions=False)
                    mudou = True
                for nome in STAFF_ROLE_NAMES:
                    cargo = _achar_cargo(guild, nome)
                    if not cargo:
                        continue
                    atual = overwrites.get(cargo)
                    if not atual or not atual.read_messages or not atual.send_messages or not atual.read_message_history:
                        overwrites[cargo] = discord.PermissionOverwrite(
                            read_messages=True, send_messages=True, read_message_history=True)
                        mudou = True
                if mudou:
                    await canal.edit(overwrites=overwrites, reason="Atualizar acesso ao ticket")
            except Exception as e:
                print(f"Não consegui arrumar {canal.name}: {e}")



def _nome_limpo(nome):
    return "".join(c for c in _normalizar(nome or "") if c.isalnum())


def _canal_familia_real(canal):
    """True se o canal (ou a categoria dele) tem familia-real no nome."""
    if "familiareal" in _nome_limpo(getattr(canal, "name", "")):
        return True
    categoria = getattr(canal, "category", None)
    return bool(categoria and "familiareal" in _nome_limpo(categoria.name))


async def _esconder_familia_real_da_d12():
    """Esconde os canais da Parceria Família Real de quem tem o cargo
    Parceria D12. Roda quando o Rei liga e quando um canal novo é criado."""
    for guild in bot.guilds:
        cargo_d12 = _achar_cargo(guild, "Parceria D12")
        if not cargo_d12:
            continue
        for canal in guild.channels:
            if not _canal_familia_real(canal):
                continue
            try:
                atual = canal.overwrites.get(cargo_d12)
                if atual and atual.view_channel is False:
                    continue
                await canal.set_permissions(
                    cargo_d12, view_channel=False,
                    reason="Parceria D12 não vê os canais da Parceria Família Real")
                print(f"Canal #{canal.name} escondido da Parceria D12")
            except Exception as e:
                print(f"Não consegui esconder #{canal.name} da Parceria D12: {e}")


async def _arrumar_itens_colocados():
    """No 📥itens-colocados, só ADM e Líder fazem as coisas.
    Os outros cargos só veem o canal e o histórico de mensagens.
    O Rei continua podendo postar o painel e os registros."""
    for guild in bot.guilds:
        for canal in guild.text_channels:
            if _canal_limpo(canal.name) != "itenscolocados":
                continue
            try:
                await canal.set_permissions(
                    guild.default_role, view_channel=True,
                    read_message_history=True, send_messages=False,
                    add_reactions=False, create_public_threads=False,
                    create_private_threads=False, send_messages_in_threads=False,
                    reason="Itens colocados: só ADM e Líder fazem, os outros só veem")
                for cargo in guild.roles:
                    if cargo.is_default():
                        continue
                    nome = _nome_limpo(cargo.name)
                    if nome in ("adm", "lider"):
                        await canal.set_permissions(
                            cargo, view_channel=True, read_message_history=True,
                            send_messages=True, add_reactions=True,
                            reason="Itens colocados: ADM e Líder podem fazer")
                    else:
                        await canal.set_permissions(
                            cargo, view_channel=True, read_message_history=True,
                            send_messages=False, add_reactions=False,
                            create_public_threads=False,
                            create_private_threads=False,
                            send_messages_in_threads=False,
                            reason="Itens colocados: só ver o canal e o histórico")
                if guild.me:
                    await canal.set_permissions(
                        guild.me, view_channel=True, read_message_history=True,
                        send_messages=True, embed_links=True, pin_messages=True,
                        reason="Rei posta o painel e os registros")
                print(f"Canal #{canal.name} arrumado: só ADM e Líder fazem")
            except Exception as e:
                print(f"Não consegui arrumar #{canal.name}: {e}")


@bot.event
async def on_guild_channel_create(canal):
    """Canal novo da Família Real já nasce escondido da Parceria D12."""
    await _esconder_familia_real_da_d12()
    await _arrumar_itens_colocados()


@bot.event
async def on_ready():
    print(f"✅ Bot online como {bot.user} (ID: {bot.user.id})")
    print(f"Servidores: {len(bot.guilds)}")
    try:
        await _garantir_cargos_equipe()
        await _arrumar_tickets_antigos()
        await _esconder_familia_real_da_d12()
        await _arrumar_itens_colocados()
        await _carregar_aniversarios()
        if not _checar_aniversarios.is_running():
            _checar_aniversarios.start()
        if not _limpar_vendas_segunda.is_running():
            _limpar_vendas_segunda.start()
        bot.add_view(TicketPanelView())
        bot.add_view(TicketOptionsView())
        bot.add_view(TicketButtonsView())
        bot.add_view(FecharTicketView())
        bot.add_view(EncomendaPanelView())
        bot.add_view(EncomendaEntregarView())
        bot.add_view(AniversarioPanelView())
        bot.add_view(VendasPanelView())
        bot.add_view(AusenciaPanelView())
        bot.add_view(DinheiroSujoPanelView())
        synced = await bot.tree.sync()
        print(f"Comandos de barra sincronizados: {len(synced)}")
    except Exception as e:
        print(f"Não consegui sincronizar comandos de barra: {e}")


@bot.event
async def on_member_join(member: discord.Member):
    print(f"➡️ {member} entrou em {member.guild.name}")

    # 0) Cargo automático "Visitante" (o cargo precisa existir no servidor
    #    e o cargo do Rei precisa estar acima dele na lista de cargos)
    if AUTO_ROLE_NAME:
        role = discord.utils.get(member.guild.roles, name=AUTO_ROLE_NAME)
        if role:
            try:
                await member.add_roles(role, reason="Cargo automático ao entrar")
                print(f"Cargo {role.name} dado para {member}")
            except Exception as e:
                print(f"Erro ao dar o cargo {role.name} para {member}: {e}")
        else:
            print(f"Cargo '{AUTO_ROLE_NAME}' não encontrado no servidor.")

    # 1) Mensagem no canal de boas-vindas
    channel = get_welcome_channel(member.guild)
    if channel:
        try:
            await channel.send(
                content=f"Olá, {member.mention}! 👋",
                embed=make_welcome_embed(member),
            )
            print(f"Mensagem enviada em #{channel.name}")
        except Exception as e:
            print(f"Erro ao enviar no canal: {e}")
    else:
        print("Nenhum canal de texto encontrado para dar boas-vindas.")

    # 2) DM de boas-vindas (opcional, pode falhar se o usuário bloqueou DMs)
    if SEND_DM:
        try:
            await member.send(
                f"Olá, {member.name}! Bem-vindo(a) ao **{member.guild.name}** 🎉\n\n"
                f"{WELCOME_MESSAGE.format(member=member.mention, user=member.name, server=member.guild.name)}"
            )
        except Exception as e:
            print(f"Não consegui enviar DM para {member}: {e}")



@bot.event
async def on_message(message: discord.Message):
    # Ignora mensagens do próprio bot
    if message.author.bot:
        return
    # Dentro de um ticket, SET ou AJUDA escritos no chat também valem
    if message.channel and "ticket-" in message.channel.name:
        texto = message.content.strip().lower()
        if texto in ("set", "pedir set", "pedir-set", "pedir um set"):
            await message.channel.send(
                f"{message.author.mention} pediu um **set**.\n"
                "Um moderador vai atender aqui mesmo.\n"
                "O Rei **não** dá o cargo direto — só depois que um moderador aprovar."
            )
        elif texto in ("ajuda", "pedir ajuda", "pedir-ajuda"):
            await message.channel.send(
                f"{message.author.mention} pediu **ajuda**.\n"
                "Escreva aqui o que você precisa, que um moderador vai atender."
            )
    await bot.process_commands(message)


@bot.tree.command(name="boas-vindas", description="Testa a mensagem de boas-vindas para você")
async def boas_vindas_teste(interaction: discord.Interaction):
    await interaction.response.send_message(
        content=f"Olá, {interaction.user.mention}! 👋",
        embed=make_welcome_embed(interaction.user),
        ephemeral=True,
    )


@bot.command(name="teste-boas-vindas")
async def teste_boas_vindas(ctx: commands.Context):
    """!teste-boas-vindas — envia a mensagem de boas-vindas no canal atual."""
    await ctx.send(
        content=f"Olá, {ctx.author.mention}! 👋",
        embed=make_welcome_embed(ctx.author),
    )




# --- Sistema de ticket por botão (sem comando para quem abre) ---
# O painel é colocado uma única vez por um moderador com /painel-ticket.
# Depois disso, quem quiser abrir um ticket só clica no botão, sem digitar comando.


class TicketButtonsView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def _avisar_ticket(self, interaction: discord.Interaction, texto: str):
        # Botão Pedir set / Pedir ajuda foi retirado do Visitante
        cargos = {_normalizar(r.name) for r in interaction.user.roles}
        if "visitante" in cargos:
            await interaction.response.send_message(
                "Esse botão foi retirado para o cargo Visitante.", ephemeral=True)
            return
        # Se o botão foi clicado fora do ticket, avisa lá dentro do ticket
        canal = interaction.channel
        if canal is None or not "ticket-" in canal.name:
            nome = f"🎫ticket-{interaction.user.name.lower().replace(' ', '-')}"[:90]
            canal_ticket = discord.utils.get(interaction.guild.text_channels, name=nome)
            if canal_ticket:
                await canal_ticket.send(texto)
                await interaction.response.send_message(
                    "Pedido enviado no seu ticket!", ephemeral=True)
                return
        await interaction.response.send_message(texto)

    @discord.ui.button(label="Pedir set", style=discord.ButtonStyle.primary,
                       custom_id="pedir_set_btn", emoji="🎁")
    async def pedir_set(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._avisar_ticket(interaction,
            f"{interaction.user.mention} escolheu **Pedir set**.\n"
            "Um moderador vai atender aqui mesmo.\n"
            "O Rei **não** dá o cargo direto — só depois que um moderador aprovar."
        )

    @discord.ui.button(label="Pedir ajuda", style=discord.ButtonStyle.secondary,
                       custom_id="pedir_ajuda_btn", emoji="🙋")
    async def pedir_ajuda(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._avisar_ticket(interaction,
            f"{interaction.user.mention} escolheu **Pedir ajuda**.\n"
            "Escreva aqui o que você precisa, que um moderador vai atender."
        )


@bot.tree.command(name="pedir-set", description="Pede um set dentro do ticket (só quem abriu o ticket)")
async def pedir_set_cmd(interaction: discord.Interaction):
    if (not interaction.channel or not "ticket-" in interaction.channel.name) and not _eh_adm(interaction.user):
        await interaction.response.send_message(
            "Use esse comando só dentro de um ticket.", ephemeral=True)
        return
    await interaction.response.send_message(
        f"{interaction.user.mention} pediu um **set**.\n"
        "Um moderador vai atender aqui mesmo.\n"
        "O Rei **não** dá o cargo direto — só depois que um moderador aprovar."
    )


class TicketOptionsView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.select(
        custom_id="ticket_opcao",
        placeholder="Escolha o que você quer pedir...",
        options=[
            discord.SelectOption(label="Pedir set", value="pedir_set",
                                 description="Pedir um set (cargo Membro)"),
            discord.SelectOption(label="Pedir ajuda", value="ajuda",
                                 description="Pedir ajuda à moderação"),
        ],
    )
    async def escolher(self, interaction: discord.Interaction, select: discord.ui.Select):
        escolha = select.values[0]
        if escolha == "pedir_set":
            await interaction.response.send_message(
                f"{interaction.user.mention} escolheu **Pedir set**.\n"
                "Um moderador vai atender aqui mesmo.\n"
                "O Rei **não** dá o cargo direto — só depois que um moderador aprovar."
            )
        else:
            await interaction.response.send_message(
                f"{interaction.user.mention} escolheu **Pedir ajuda**.\n"
                "Escreva aqui o que você precisa, que um moderador vai atender."
            )


async def _mandar_conversa_do_ticket(canal, quem_fechou):
    """Ao fechar, manda a conversa do ticket em arquivo para quem abriu."""
    try:
        mensagens = [m async for m in canal.history(limit=500, oldest_first=True)]
    except Exception as e:
        print(f"Não consegui ler a conversa do ticket: {e}")
        return
    # Quem abriu: procura no quadro do ticket; se não achar, pelo nome do canal
    quem_abriu = None
    for m in mensagens:
        for embed in m.embeds:
            for campo in embed.fields:
                if "criado" in _normalizar(campo.name) or "quem abriu" in _normalizar(campo.name):
                    ids = re.findall(r"<@!?(\d+)>", campo.value or "")
                    if ids and canal.guild:
                        quem_abriu = canal.guild.get_member(int(ids[0]))
            if quem_abriu:
                break
        if quem_abriu:
            break
    if quem_abriu is None and canal.guild:
        sufixo = canal.name
        for prefixo in ("🎫ticket-", "ticket-", "ausencia-"):
            if sufixo.startswith(prefixo):
                sufixo = sufixo[len(prefixo):]
        for membro in canal.guild.members:
            if membro.name.lower().replace(" ", "-") == sufixo:
                quem_abriu = membro
                break
    if quem_abriu is None or quem_abriu.bot:
        print(f"Não achei quem abriu o ticket #{canal.name} para mandar a conversa")
        return
    linhas = [f"🎫 Ticket de {quem_abriu.display_name} — Xadrez New", ""]
    registros = []
    def _nome_de(uid):
        membro = canal.guild.get_member(int(uid)) if canal.guild else None
        return membro.display_name if membro else "alguém"
    for m in mensagens:
        texto = m.content or ""
        for embed in m.embeds:
            titulo = embed.title or ""
            if "Ticket aberto" in titulo or "Ticket de ausência" in titulo:
                continue
            if "Ticket assumido" in titulo:
                quem = re.findall(r"<@!?(\d+)>", embed.description or "")
                texto = f"{_nome_de(quem[0])} assumiu este ticket 🙋" if quem else "Ticket assumido 🙋"
                continue
            partes = [titulo, embed.description or ""]
            texto = (texto + "\n" + "\n".join(p for p in partes if p)).strip()
        texto = re.sub(r"<@!?(\d+)>", lambda mm: _nome_de(mm.group(1)), texto)
        texto = texto.replace("**", "")
        anexos = " ".join(a.url for a in m.attachments)
        if anexos:
            texto = (texto + "\n" + anexos).strip()
        if texto and "Fechando este ticket" not in texto:
            quando = m.created_at.astimezone(timezone(timedelta(hours=-3)))
            linhas.append(f"{quando:%d/%m}  {m.author.display_name}: {texto}  {quando:%H:%M}")
            registros.append((f"{quando:%d/%m}", f"{m.author.display_name}: {texto}", f"{quando:%H:%M}"))
    import base64, html as _html, os as _os
    _logo_b64 = ""
    _logo_path = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "logo-xadrez.jpg")
    if _os.path.exists(_logo_path):
        with open(_logo_path, "rb") as _f:
            _logo_b64 = base64.b64encode(_f.read()).decode()
    _linhas_html = "".join(
        f'<div class="msg"><span class="dia">{_html.escape(dia)}</span>'
        f'<span class="texto">{_html.escape(texto_linha)}</span>'
        f'<span class="hora">{_html.escape(hora)}</span></div>'
        for dia, texto_linha, hora in registros)
    _pagina = f"""<!DOCTYPE html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ticket fechado - Xadrez New</title>
<style>body{{background:#0c0c10;color:#fff;font-family:Arial,sans-serif;margin:0;padding:20px}}
.caixa{{max-width:760px;margin:auto;border:3px solid #ffc800;border-radius:24px;padding:24px}}
.topo{{display:flex;gap:20px;align-items:center}} .topo img{{width:150px;height:150px;border-radius:16px}}
h1{{color:#ffd200;margin:0}} .sub{{color:#c8c8d2}}
.msg{{background:#20202a;border-radius:14px;padding:14px;margin:12px 0;display:flex;gap:14px}}
.dia,.hora{{color:#aaaab8}} .texto{{flex:1}}</style></head><body><div class="caixa">
<div class="topo"><img src="data:image/jpeg;base64,{_logo_b64}" alt="Logo Xadrez">
<div><h1>Ticket fechado</h1><p class="sub">de {_html.escape(quem_abriu.display_name)}<br>Xadrez New</p></div></div>
{_linhas_html}</div></body></html>"""
    arquivo = discord.File(io.BytesIO(_pagina.encode("utf-8")),
                           filename=f"conversa-{canal.name}.html")
    try:
        await quem_abriu.send(
            "🎫 Seu ticket no Xadrez New foi fechado. "
            "Aqui está a conversa dele em arquivo, pra você guardar. 💛",
            file=arquivo)
        print(f"Conversa do ticket #{canal.name} enviada para {quem_abriu}")
    except Exception as e:
        print(f"Não consegui mandar a conversa do ticket para {quem_abriu}: {e}")


class SoFecharTicketView(discord.ui.View):
    """Depois que alguém assume, fica só o botão Fechar ticket."""
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Fechar ticket", style=discord.ButtonStyle.red,
                       custom_id="fechar_ticket", emoji="🔒")
    async def fechar(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_ticket_staff(interaction.user):
            await interaction.response.send_message(
                "Só Adm, Líder, Gerente, Gerente de Farme ou Recrutador podem fechar o ticket.", ephemeral=True)
            return
        try:
            await interaction.response.send_message("Fechando este ticket em 5 segundos...")
        except Exception:
            pass
        await _mandar_conversa_do_ticket(interaction.channel, interaction.user)
        await asyncio.sleep(5)
        try:
            await interaction.channel.delete(reason="Ticket fechado por moderador")
        except Exception as e:
            print(f"Erro ao fechar ticket: {e}")


class FecharTicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Assumir ticket", style=discord.ButtonStyle.green,
                       custom_id="assumir_ticket", emoji="🙋")
    async def assumir(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_ticket_staff(interaction.user):
            await interaction.response.send_message(
                "Só Adm, Líder, Gerente, Gerente de Farme ou Recrutador podem assumir o ticket.", ephemeral=True)
            return
        embed = discord.Embed(
            title="🙋 Ticket assumido",
            description=(
                f"✅ {interaction.user.mention} assumiu este ticket "
                "e vai atender você aqui mesmo.\n\n"
                f"👤 **Atendendo:** {interaction.user.mention}"),
            color=discord.Color.green(),
            timestamp=datetime.now(timezone.utc))
        if interaction.user.display_avatar:
            embed.set_thumbnail(url=interaction.user.display_avatar.url)
        # Tira o botão Assumir da mensagem do ticket: fica só Fechar
        try:
            await interaction.message.edit(view=SoFecharTicketView())
        except Exception as e:
            print(f"Não consegui tirar o botão Assumir: {e}")
        await interaction.response.send_message(embed=embed)
        try:
            mensagem = await interaction.original_response()
            await mensagem.pin(reason="Quem está atendendo o ticket")
        except Exception as e:
            print(f"Não consegui fixar a mensagem de quem assumiu: {e}")

    @discord.ui.button(label="Fechar ticket", style=discord.ButtonStyle.red,
                       custom_id="fechar_ticket", emoji="🔒")
    async def fechar(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_ticket_staff(interaction.user):
            await interaction.response.send_message(
                "Só Adm, Líder, Gerente, Gerente de Farme ou Recrutador podem fechar o ticket.", ephemeral=True)
            return
        try:
            await interaction.response.send_message("Fechando este ticket em 5 segundos...")
        except Exception:
            pass
        await _mandar_conversa_do_ticket(interaction.channel, interaction.user)
        await asyncio.sleep(5)
        try:
            await interaction.channel.delete(reason="Ticket fechado por moderador")
        except Exception as e:
            print(f"Erro ao fechar ticket: {e}")


class TicketPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Abrir ticket", style=discord.ButtonStyle.blurple,
                       custom_id="abrir_ticket", emoji="🎫")
    async def abrir(self, interaction: discord.Interaction, button: discord.ui.Button):
        # Responde na hora para o Discord não expirar o clique enquanto cria o canal
        await interaction.response.defer(ephemeral=True)
        member = interaction.user
        guild = interaction.guild
        ticket_name = f"🎫ticket-{member.name.lower().replace(' ', '-')}"[:90]
        existing = discord.utils.get(guild.text_channels, name=ticket_name)
        if existing:
            await interaction.followup.send(
                f"Você já tem um ticket aberto: {existing.mention}", ephemeral=True)
            return
        overwrites = {
            # Resto do servidor: tudo bloqueado no ticket
            guild.default_role: discord.PermissionOverwrite(
                read_messages=False, send_messages=False,
                read_message_history=False, add_reactions=False),
            member: discord.PermissionOverwrite(read_messages=True, send_messages=True, read_message_history=True),
            guild.me: discord.PermissionOverwrite(read_messages=True, send_messages=True, read_message_history=True),
        }
        # Só quem abriu e a equipe veem o ticket.
        # O cargo Visitante NÃO ganha acesso, senão todos os Visitantes
        # conseguiriam ver o ticket dos outros.
        # Só os cargos da equipe podem ver e atender o ticket
        for role_name in STAFF_ROLE_NAMES:
            staff_role = _achar_cargo(guild, role_name)
            if staff_role:
                overwrites[staff_role] = discord.PermissionOverwrite(
                    read_messages=True, send_messages=True, read_message_history=True)
        try:
            ticket = await guild.create_text_channel(
                ticket_name, overwrites=overwrites,
                topic=f"Ticket de {member} (ID: {member.id})",
                reason=f"Ticket aberto por {member}",
            )
        except Exception as e:
            print(f"Erro ao criar ticket para {member}: {e}")
            await interaction.followup.send(
                "Não consegui criar seu ticket. Avise um moderador.", ephemeral=True)
            return
        # No canal do ticket, só aparece o botão de fechar para a equipe.
        # As opções de pedir ficam só para quem abriu, numa mensagem só dele.
        embed_ticket = discord.Embed(
            title="🎫 Ticket aberto",
            description=f"Olá, {member.mention}!\n\n"
                        "Obrigado por entrar em contato. Um moderador vai atender você aqui mesmo.\n\n"
                        "Para pedir um set, escreva **SET** dentro deste ticket.",
            color=discord.Color.blurple(),
        )
        embed_ticket.add_field(name="Criado por", value=member.mention, inline=True)
        embed_ticket.add_field(name="Status", value="🟢 Aberto", inline=True)
        embed_ticket.add_field(
            name="Equipe",
            value="Adm • Líder • Gerente • Gerente de Farme • Recrutador",
            inline=False)
        await ticket.send(embed=embed_ticket, view=FecharTicketView())
        await interaction.followup.send(
            f"Ticket criado! Fala com a moderação aqui: {ticket.mention}",
            ephemeral=True)




@bot.tree.command(name="mostrar-fechar", description="Mostra de novo o botão de fechar ticket aqui (equipe)")
async def mostrar_fechar_cmd(interaction: discord.Interaction):
    if not is_ticket_staff(interaction.user):
        await interaction.response.send_message(
            "Só Adm, Líder, Gerente, Gerente de Farme ou Recrutador podem usar isso.", ephemeral=True)
        return
    if (not interaction.channel or not "ticket-" in interaction.channel.name) and not _eh_adm(interaction.user):
        await interaction.response.send_message(
            "Use esse comando só dentro de um ticket.", ephemeral=True)
        return
    await interaction.response.send_message(
        "Quando resolver, um moderador fecha o ticket:",
        view=FecharTicketView(),
    )


@bot.tree.command(name="fechar-ticket", description="Fecha este ticket (Adm, Líder, Gerente, Gerente de Farme ou Recrutador)")
async def fechar_ticket_cmd(interaction: discord.Interaction):
    if not is_ticket_staff(interaction.user):
        await interaction.response.send_message(
            "Só Adm, Líder, Gerente, Gerente de Farme ou Recrutador podem fechar o ticket.", ephemeral=True)
        return
    if (not interaction.channel or not "ticket-" in interaction.channel.name) and not _eh_adm(interaction.user):
        await interaction.response.send_message(
            "Use esse comando só dentro de um ticket.", ephemeral=True)
        return
    try:
        await interaction.response.send_message("Fechando este ticket em 5 segundos...")
    except Exception:
        pass
    await _mandar_conversa_do_ticket(interaction.channel, interaction.user)
    await asyncio.sleep(5)
    try:
        await interaction.channel.delete(reason="Ticket fechado por moderador")
    except Exception as e:
        print(f"Erro ao fechar ticket: {e}")


@bot.tree.command(name="painel-ticket", description="Coloca o botão de abrir ticket neste canal (só moderadores)")
async def painel_ticket(interaction: discord.Interaction):
    if not is_ticket_staff(interaction.user):
        await interaction.response.send_message(
            "Só Adm, Líder, Gerente, Gerente de Farme ou Recrutador podem colocar o painel.", ephemeral=True)
        return
    embed = discord.Embed(
        title="🎫 Abrir ticket",
        description="Precisa de ajuda ou quer pedir um set?\n\n"
                    "Clique no botão abaixo para abrir um ticket privado. "
                    "Só você e a moderação vão ver. Um moderador vai atender você lá dentro.",
        color=discord.Color.blurple(),
    )
    await interaction.channel.send(embed=embed, view=TicketPanelView())
    await interaction.response.send_message("✅ Painel de ticket colocado!", ephemeral=True)
    print(f"Painel de ticket colocado em #{interaction.channel.name} por {interaction.user}")




# ---------- Painel de encomendas (itens do jogo) ----------
# Painel fica no canal 📦pedidos-encomendas-d12. A pessoa escolhe o item
# (êxtase ou colete), digita a quantidade, e o pedido aparece direto no
# canal 📦pedidos-encomendas.

def _canal_limpo(nome):
    """Nome do canal sem emoji, traço, acento ou maiúscula, para comparar."""
    return "".join(c for c in _normalizar(nome) if c.isalnum())


def _achar_canal(guild, nome_limpo):
    for canal in guild.text_channels:
        if _canal_limpo(canal.name) == nome_limpo:
            return canal
    return None


class EncomendaModal(discord.ui.Modal):
    """Janelinha para a pessoa digitar a quantidade do pedido."""

    def __init__(self, item, emoji):
        super().__init__(title=f"Encomenda de {item}")
        self.item = item
        self.emoji = emoji
        self.quantidade = discord.ui.TextInput(
            label="Quantidade",
            placeholder="Exemplo: 10",
            required=True,
            max_length=6,
        )
        self.add_item(self.quantidade)

    async def on_submit(self, interaction: discord.Interaction):
        texto = str(self.quantidade.value).strip()
        if not texto.isdigit() or int(texto) <= 0:
            await interaction.response.send_message(
                "Digite só um número maior que zero. Exemplo: 10", ephemeral=True)
            return
        quantidade = int(texto)
        canal_pedidos = _achar_canal(interaction.guild, "pedidosencomendas")
        if not canal_pedidos:
            await interaction.response.send_message(
                "Não achei o canal 📦pedidos-encomendas no servidor. "
                "Crie esse canal primeiro e tente de novo.", ephemeral=True)
            return
        embed = discord.Embed(
            title="📦 Nova encomenda",
            color=discord.Color.orange(),
        )
        embed.add_field(name="Quem pediu", value=interaction.user.mention, inline=False)
        cargos = [r for r in interaction.user.roles if not r.is_default()]
        cargos.sort(key=lambda r: r.position, reverse=True)
        embed.add_field(
            name="Cargos",
            value=" ".join(r.mention for r in cargos) if cargos else "Sem cargo",
            inline=False)
        embed.add_field(name="Item", value=f"{self.emoji} {self.item}", inline=True)
        embed.add_field(name="Quantidade", value=str(quantidade), inline=True)
        embed.add_field(name="Status", value="🟡 Aguardando", inline=True)
        try:
            await canal_pedidos.send(embed=embed, view=EncomendaEntregarView())
        except Exception as e:
            print(f"Erro ao mandar encomenda: {e}")
            await interaction.response.send_message(
                "Não consegui mandar seu pedido. Avise um moderador.", ephemeral=True)
            return
        await interaction.response.send_message(
            f"✅ Pedido enviado! {quantidade}x {self.emoji} {self.item}. "
            "Ele já apareceu no canal 📦pedidos-encomendas.", ephemeral=True)
        print(f"Encomenda de {interaction.user}: {quantidade}x {self.item}")


class EncomendaPanelView(discord.ui.View):
    """Botões do painel de encomendas. Ficam funcionando mesmo se o Rei reiniciar."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Êxtase", emoji="💊", style=discord.ButtonStyle.primary,
                       custom_id="encomenda_extase")
    async def encomenda_extase(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(EncomendaModal("êxtase", "💊"))

    @discord.ui.button(label="Colete", emoji="🦺", style=discord.ButtonStyle.success,
                       custom_id="encomenda_colete")
    async def encomenda_colete(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(EncomendaModal("colete", "🦺"))



class EncomendaEntregueView(discord.ui.View):
    """Botão apagado que fica no pedido depois de entregue."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Entregue", emoji="✅", style=discord.ButtonStyle.success,
                       custom_id="encomenda_ja_entregue", disabled=True)
    async def ja_entregue(self, interaction: discord.Interaction, button: discord.ui.Button):
        pass


class EncomendaEntregarView(discord.ui.View):
    """Botão no pedido para marcar como entregue. Todos os cargos podem,
    menos quem só tem o cargo Visitante."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Marcar como entregue", emoji="✅",
                       style=discord.ButtonStyle.success, custom_id="encomenda_entregue")
    async def marcar_entregue(self, interaction: discord.Interaction, button: discord.ui.Button):
        cargos = [r for r in interaction.user.roles if not r.is_default()]
        if not any(_normalizar(r.name) != "visitante" for r in cargos):
            await interaction.response.send_message(
                "Visitante não pode marcar o pedido como entregue.", ephemeral=True)
            return
        mensagem = interaction.message
        if not mensagem or not mensagem.embeds:
            await interaction.response.send_message(
                "Não achei esse pedido para atualizar.", ephemeral=True)
            return
        embed = mensagem.embeds[0]
        for i, campo in enumerate(embed.fields):
            if _normalizar(campo.name) == "status":
                embed.set_field_at(i, name="Status", value="✅ Entregue", inline=True)
                break
        embed.color = discord.Color.green()
        await interaction.response.edit_message(embed=embed, view=EncomendaEntregueView())
        print(f"Encomenda marcada como entregue por {interaction.user}")


@bot.tree.command(name="painel-encomenda", description="Coloca o painel de encomendas neste canal (só moderadores)")
async def painel_encomenda(interaction: discord.Interaction):
    if not is_ticket_staff(interaction.user):
        await interaction.response.send_message(
            "Só Adm, Líder, Gerente, Gerente de Farme ou Recrutador podem colocar o painel.",
            ephemeral=True)
        return
    if (not interaction.channel or _canal_limpo(interaction.channel.name) != "pedidosencomendasd12") and not _eh_adm(interaction.user):
        await interaction.response.send_message(
            "Use esse comando no canal 📦pedidos-encomendas-d12.", ephemeral=True)
        return
    embed = discord.Embed(
        title="📦 Fazer encomenda",
        description="Escolha o que você quer encomendar nos botões abaixo.\n\n"
                    "Depois é só digitar a quantidade. "
                    "Seu pedido aparece direto no canal 📦pedidos-encomendas.",
        color=discord.Color.orange(),
    )
    await interaction.channel.send(embed=embed, view=EncomendaPanelView())
    await interaction.response.send_message("✅ Painel de encomenda colocado!", ephemeral=True)
    print(f"Painel de encomenda colocado em #{interaction.channel.name} por {interaction.user}")


def _bolinha_cor(cor):
    """Bolinha colorida mais parecida com a cor do cargo, para a lista
    do /tirar-cargo ficar fácil de reconhecer (o Discord não deixa
    pintar o nome do cargo nessa lista)."""
    if not cor or cor.value == 0:
        return "⚪"
    paleta = [
        ("🔴", (255, 0, 0)),
        ("🟠", (255, 140, 0)),
        ("🟡", (255, 220, 0)),
        ("🟢", (0, 200, 0)),
        ("🔵", (0, 90, 255)),
        ("🟣", (150, 0, 255)),
        ("🟤", (140, 80, 40)),
        ("⚫", (0, 0, 0)),
        ("⚪", (255, 255, 255)),
    ]
    alvo = (cor.r, cor.g, cor.b)
    return min(paleta, key=lambda item: sum(
        (a - b) ** 2 for a, b in zip(alvo, item[1])))[0]


async def _cargos_da_pessoa(interaction: discord.Interaction, current: str):
    """Lista TODOS os cargos do servidor, incluindo Visitante,
    para aparecerem todos na hora de escolher no /tirar-cargo.
    Se tiver muitos cargos, é só começar a digitar o nome."""
    if not interaction.guild:
        return []
    cargos = [r for r in interaction.guild.roles if not r.is_default()]
    cargos.sort(key=lambda r: r.position, reverse=True)
    busca = _normalizar(current)
    return [
        app_commands.Choice(name=f"{_bolinha_cor(r.color)} {r.name}"[:100], value=str(r.id))
        for r in cargos if busca in _normalizar(r.name)
    ][:25]



async def _parabenizar_promocao(guild, membro, cargo):
    """Manda a mensagem de parabéns pela promoção no canal ⬆️upamento."""
    canal = None
    for c in guild.text_channels:
        if _canal_limpo(c.name) == "upamento":
            canal = c
            break
    if not canal:
        return
    embed = discord.Embed(
        title="🎉⬆️ PROMOÇÃO! ⬆️🎉",
        description=(
            "🏆🎊🏆🎊🏆🎊🏆🎊🏆\n\n"
            f"🥳 Parabéns, {membro.mention}! 🥳\n\n"
            f"⭐ Você subiu de cargo e agora é {cargo.mention}! ⭐\n\n"
            "🚀 Continue assim, rumo ao topo! 👑\n\n"
            "🎉🏆⭐⬆️👑⬆️⭐🏆🎉"),
        color=discord.Color.gold(),
        timestamp=datetime.now(timezone.utc))
    if membro.display_avatar:
        embed.set_thumbnail(url=membro.display_avatar.url)
    embed.set_footer(text="Equipe Xadrez New")
    try:
        await canal.send(content=f"🎉 {membro.mention} 🎉", embed=embed)
    except Exception as e:
        print(f"Não consegui mandar os parabéns da promoção: {e}")

@bot.tree.command(name="dar-cargo", description="Dá um cargo para alguém (só Adm, Líder e Gerente)")
@app_commands.describe(membro="Para quem você quer dar o cargo", cargo="Qual cargo você quer dar")
@app_commands.autocomplete(cargo=_cargos_da_pessoa)
async def dar_cargo_cmd(interaction: discord.Interaction, membro: discord.Member, cargo: str):
    cargos_quem = {_normalizar(r.name) for r in interaction.user.roles}
    if "lider" not in cargos_quem and "gerente" not in cargos_quem and "adm" not in cargos_quem:
        await interaction.response.send_message(
            "Só Adm, Líder e Gerente podem dar cargo.", ephemeral=True)
        return
    # O cargo vem da lista (ID) ou digitado (nome)
    cargo_obj = None
    if cargo.isdigit():
        cargo_obj = interaction.guild.get_role(int(cargo)) if interaction.guild else None
    if not cargo_obj:
        cargo_obj = _achar_cargo(interaction.guild, cargo) if interaction.guild else None
    if not cargo_obj:
        await interaction.response.send_message(
            "Não achei esse cargo. Escolha um cargo da lista.", ephemeral=True)
        return
    cargo = cargo_obj
    if cargo in membro.roles:
        await interaction.response.send_message(
            f"{membro.mention} já tem o cargo {cargo.mention}.", ephemeral=True)
        return
    try:
        await membro.add_roles(cargo, reason=f"Cargo dado por {interaction.user} com /dar-cargo")
    except Exception as e:
        print(f"Erro ao dar cargo {cargo} para {membro}: {e}")
        await interaction.response.send_message(
            "Não consegui dar esse cargo. O cargo do Rei precisa estar acima desse cargo na lista de cargos do servidor.",
            ephemeral=True)
        return
    await _parabenizar_promocao(interaction.guild, membro, cargo)
    await _responder(interaction,
        f"✅ {membro.mention} subiu para o cargo {cargo.mention}! Parabéns! 🎉")


async def _responder(interaction, texto, ephemeral=True):
    """Responde ao comando sem erro, mesmo se já tiver sido respondido."""
    try:
        if interaction.response.is_done():
            await interaction.followup.send(texto, ephemeral=ephemeral)
        else:
            await interaction.response.send_message(texto, ephemeral=ephemeral)
    except Exception as e:
        print(f"Erro ao responder comando: {e}")


# Ordem de subida, do menor para o maior
ORDEM_CARGOS = ["Visitante", "Membro", "Elite", "Recrutador", "Gerente de Farme", "Gerente", "Líder"]

@bot.tree.command(name="upar", description="Sobe uma pessoa um nível na hierarquia (só no canal ⬆️upamento, só Adm, Líder e Gerente)")
@app_commands.describe(membro="Quem você quer subir de cargo")
async def upar_cmd(interaction: discord.Interaction, membro: discord.Member):
    # Só no canal ⬆️upamento (ignora emoji, traço e maiúscula no nome do canal)
    nome_canal = _normalizar(interaction.channel.name) if interaction.channel else ""
    nome_canal = "".join(c for c in nome_canal if c.isalnum())
    if nome_canal != "upamento" and not _eh_adm(interaction.user):
        await interaction.response.send_message(
            "Esse comando só funciona no canal #⬆️upamento.", ephemeral=True)
        return
    # Só Adm, Líder e Gerente podem usar
    cargos_quem = {_normalizar(r.name) for r in interaction.user.roles}
    if "lider" not in cargos_quem and "gerente" not in cargos_quem and "adm" not in cargos_quem:
        await interaction.response.send_message(
            "Só Adm, Líder e Gerente podem subir alguém de cargo.", ephemeral=True)
        return
    # Qual é o cargo atual da pessoa, na ordem de subida?
    cargos_atuais = {_normalizar(r.name): r for r in membro.roles}
    indice_atual = -1
    cargo_atual = None
    for i, nome in enumerate(ORDEM_CARGOS):
        if _normalizar(nome) in cargos_atuais:
            indice_atual = i
            cargo_atual = cargos_atuais[_normalizar(nome)]
    if indice_atual >= len(ORDEM_CARGOS) - 1:
        await interaction.response.send_message(
            f"{membro.mention} já está no cargo mais alto da hierarquia.", ephemeral=True)
        return
    proximo_nome = ORDEM_CARGOS[indice_atual + 1]
    proximo_cargo = _achar_cargo(interaction.guild, proximo_nome)
    if not proximo_cargo:
        await interaction.response.send_message(
            f"O cargo {proximo_nome} não existe no servidor. Crie ele primeiro.", ephemeral=True)
        return
    try:
        await membro.add_roles(proximo_cargo, reason=f"Subiu de cargo por {interaction.user} com /upar")
        if cargo_atual:
            await membro.remove_roles(cargo_atual, reason=f"Subiu de {cargo_atual.name} para {proximo_cargo.name}")
    except Exception as e:
        print(f"Erro ao subir {membro}: {e}")
        await interaction.response.send_message(
            "Não consegui subir essa pessoa. O cargo do Rei precisa estar acima desse cargo na lista de cargos do servidor.",
            ephemeral=True)
        return
    await _parabenizar_promocao(interaction.guild, membro, proximo_cargo)
    await _responder(interaction,
        f"⬆️ {membro.mention} subiu de cargo! Agora é {proximo_cargo.mention}! 🎉")


@bot.tree.command(name="tirar-cargo", description="Tira um cargo de alguém (só Adm, Líder e Gerente)")
@app_commands.describe(membro="De quem você quer tirar o cargo", cargo="Qual cargo você quer tirar")
@app_commands.autocomplete(cargo=_cargos_da_pessoa)
async def tirar_cargo_cmd(interaction: discord.Interaction, membro: discord.Member, cargo: str):
    cargos_quem = {_normalizar(r.name) for r in interaction.user.roles}
    if "lider" not in cargos_quem and "gerente" not in cargos_quem and "adm" not in cargos_quem:
        await interaction.response.send_message(
            "Só Adm, Líder e Gerente podem tirar cargo.", ephemeral=True)
        return
    # O cargo vem da lista (ID) ou digitado (nome)
    cargo_obj = None
    if cargo.isdigit():
        cargo_obj = interaction.guild.get_role(int(cargo)) if interaction.guild else None
    if not cargo_obj:
        cargo_obj = _achar_cargo(interaction.guild, cargo) if interaction.guild else None
    if not cargo_obj:
        await interaction.response.send_message(
            "Não achei esse cargo. Escolha um cargo da lista.", ephemeral=True)
        return
    cargo = cargo_obj
    if cargo not in membro.roles:
        await interaction.response.send_message(
            f"{membro.mention} não tem o cargo {cargo.mention}.", ephemeral=True)
        return
    try:
        await membro.remove_roles(cargo, reason=f"Cargo retirado por {interaction.user} com /tirar-cargo")
    except Exception as e:
        print(f"Erro ao tirar cargo {cargo} de {membro}: {e}")
        await interaction.response.send_message(
            "Não consegui tirar esse cargo. O cargo do Rei precisa estar acima desse cargo na lista de cargos do servidor.",
            ephemeral=True)
        return
    await _responder(interaction,
        f"✅ Tirei o cargo {cargo.mention} de {membro.mention}.")



@bot.tree.command(name="aviso", description="Manda um aviso no canal de avisos marcando todo mundo (só a equipe do ticket)")
@app_commands.describe(texto="O texto do aviso")
async def aviso(interaction: discord.Interaction, texto: str):
    if not is_ticket_staff(interaction.user):
        await interaction.response.send_message(
            "Só a equipe do ticket (Adm, Líder, Gerente, Gerente de Farme e Recrutador) pode mandar aviso. 🔒",
            ephemeral=True)
        return
    texto = (texto or "").strip()
    if not texto:
        await interaction.response.send_message("Escreva o texto do aviso. ✍️", ephemeral=True)
        return
    canal = None
    for c in interaction.guild.text_channels:
        if _canal_limpo(c.name) == "avisos":
            canal = c
            break
    if not canal:
        await interaction.response.send_message(
            "Não achei o canal 🚨avisos no servidor. Crie um canal com esse nome e tente de novo. 👀",
            ephemeral=True)
        return
    embed = discord.Embed(
        description=(f"{texto}\n\n"
                     "━━━━━━━━━━━━━━━━━━━━\n"
                     "Obrigado pela atenção! 🙏"),
        color=discord.Color.red(),
        timestamp=datetime.now(timezone.utc))
    embed.set_author(name="Xadrez New • Aviso oficial")
    embed.set_footer(text=f"Equipe Xadrez New • Enviado por {interaction.user.display_name}")
    arquivo = None
    embeds = [embed]
    caminho_giroflex = os.path.join(os.path.dirname(os.path.abspath(__file__)), "giroflex.gif")
    if os.path.exists(caminho_giroflex):
        # topo da mensagem: giroflex menor em cada canto, com o título no meio
        topo = discord.Embed(color=discord.Color.red())
        topo.set_image(url="attachment://giroflex.gif")
        embeds = [topo, embed]
        arquivo = discord.File(caminho_giroflex, filename="giroflex.gif")
    await canal.send(content="@everyone", embeds=embeds, file=arquivo,
                     allowed_mentions=discord.AllowedMentions(everyone=True))
    await _responder(interaction, f"✅ Aviso enviado no canal {canal.mention}!")





# ---------- Ticket de ausência ----------
def _canal_ausencia(guild):
    for canal in guild.text_channels:
        if _canal_limpo(canal.name) == "ausencia":
            return canal
    return None


class AusenciaModal(discord.ui.Modal, title="💤 Minha ausência"):
    dias = discord.ui.TextInput(
        label="Quantos dias vai ficar fora?", placeholder="Exemplo: 5", max_length=3)
    motivo = discord.ui.TextInput(
        label="Motivo", placeholder="Exemplo: Viagem com a família",
        style=discord.TextStyle.paragraph, max_length=500)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            dias = int(self.dias.value.strip())
            if dias <= 0:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(
                "A quantidade de dias precisa ser um número maior que zero. 👀",
                ephemeral=True)
            return
        guild = interaction.guild
        member = interaction.user
        nome = f"ausencia-{member.name.lower().replace(' ', '-')}"[:90]
        existente = discord.utils.get(guild.text_channels, name=nome)
        if existente:
            await interaction.response.send_message(
                f"Você já tem um ticket de ausência aberto: {existente.mention}",
                ephemeral=True)
            return
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(
                read_messages=False, send_messages=False,
                read_message_history=False, add_reactions=False),
            member: discord.PermissionOverwrite(
                read_messages=True, send_messages=True, read_message_history=True),
            guild.me: discord.PermissionOverwrite(
                read_messages=True, send_messages=True, read_message_history=True),
        }
        # Só quem abriu e a equipe do ticket veem
        for role_name in STAFF_ROLE_NAMES:
            staff_role = _achar_cargo(guild, role_name)
            if staff_role:
                overwrites[staff_role] = discord.PermissionOverwrite(
                    read_messages=True, send_messages=True, read_message_history=True)
        try:
            ticket = await guild.create_text_channel(
                nome, overwrites=overwrites,
                topic=f"Ausência de {member} (ID: {member.id})",
                reason=f"Ticket de ausência aberto por {member}")
        except Exception as e:
            print(f"Erro ao criar ticket de ausência para {member}: {e}")
            await interaction.response.send_message(
                "Não consegui criar seu ticket de ausência. Avise um moderador.",
                ephemeral=True)
            return
        embed = discord.Embed(
            title="💤 Ticket de ausência",
            description=(
                f"👤 **Quem abriu:** {member.mention}\n"
                f"📅 **Dias fora:** {dias}\n"
                f"📝 **Motivo:** {self.motivo.value.strip()}\n\n"
                "🔒 Só quem abriu e a equipe veem este ticket."),
            color=discord.Color.blurple(),
            timestamp=datetime.now(timezone.utc))
        if member.display_avatar:
            embed.set_thumbnail(url=member.display_avatar.url)
        embed.set_footer(text="Equipe Xadrez New")
        await ticket.send(embed=embed, view=FecharTicketView())
        await interaction.response.send_message(
            f"💤 Ticket de ausência criado! Fala com a equipe aqui: {ticket.mention}",
            ephemeral=True)


class AusenciaPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Avisar minha ausência", emoji="💤",
                       style=discord.ButtonStyle.primary, custom_id="ausencia_abrir")
    async def abrir(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(AusenciaModal())


@bot.tree.command(name="painel-ausencia", description="Coloca o painel de ausência no canal 💤ausência (só a equipe)")
async def painel_ausencia(interaction: discord.Interaction):
    if not is_ticket_staff(interaction.user):
        await interaction.response.send_message(
            "Só a equipe do ticket pode colocar o painel de ausência. 🔒", ephemeral=True)
        return
    canal = _canal_ausencia(interaction.guild)
    if not canal:
        await interaction.response.send_message(
            "Não achei o canal 💤ausência no servidor. Crie um canal com esse nome e tente de novo. 👀",
            ephemeral=True)
        return
    embed = discord.Embed(
        title="💤 Avisar ausência",
        description=("Vai ficar fora uns dias? Toque no botão abaixo. 💤\n\n"
                     "Você vai colocar **quantos dias** vai ficar fora "
                     "e o **motivo**."),
        color=discord.Color.blurple())
    await canal.send(embed=embed, view=AusenciaPanelView())
    await _responder(interaction, f"✅ Painel de ausência colocado no canal {canal.mention}!")

# ---------- Vendas / relatório ----------
def _canal_vendas(guild):
    for canal in guild.text_channels:
        if _canal_limpo(canal.name) == "vendasrelatorio":
            return canal
    return None


def _pode_registrar_venda(member):
    # Todos os cargos podem, menos Visitante, Parceria Família Real
    # e Parceria D12. Quem só tem esses cargos, ou nenhum, não pode.
    if member.guild_permissions.administrator:
        return True
    for cargo in member.roles:
        if cargo.is_default():
            continue
        nome = _nome_limpo(cargo.name)
        if nome in ("visitante", "parceriafamiliareal", "parceriad12"):
            continue
        return True
    return False


class VendaModal(discord.ui.Modal):
    def __init__(self, item, emoji):
        super().__init__(title=f"{emoji} Registrar venda de {item.lower()}")
        self.item = item
        self.emoji = emoji
        self.quem_vendeu = discord.ui.TextInput(
            label="Quem vendeu", placeholder="Nome de quem vendeu", max_length=100)
        self.quantidade = discord.ui.TextInput(
            label="Quantidade", placeholder="Exemplo: 10", max_length=6)
        self.pra_quem = discord.ui.TextInput(
            label="Pra quem vendeu", placeholder="Nome de quem comprou", max_length=100)
        self.valor = discord.ui.TextInput(
            label="Valor total", placeholder="Exemplo: 1500", max_length=20)
        self.add_item(self.quem_vendeu)
        self.add_item(self.pra_quem)
        self.add_item(self.quantidade)
        self.add_item(self.valor)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            quantidade = int(self.quantidade.value.strip())
            if quantidade <= 0:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(
                "A quantidade precisa ser um número maior que zero. 👀", ephemeral=True)
            return
        canal = _canal_vendas(interaction.guild)
        if not canal:
            await interaction.response.send_message(
                "Não achei o canal 📊vendas-relatório no servidor. 👀", ephemeral=True)
            return
        valor_texto = self.valor.value.strip()
        try:
            valor_num = float(valor_texto.replace("R$", "").replace(".", "").replace(",", ".").strip())
            valor_texto = f"R$ {valor_num:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        except ValueError:
            pass
        embed = discord.Embed(
            title="📊 Venda registrada",
            description=(
                f"{self.emoji} **Item:** {self.item}\n"
                f"👤 **Quem vendeu:** {self.quem_vendeu.value.strip()}\n"
                f"🛒 **Pra quem vendeu:** {self.pra_quem.value.strip()}\n"
                f"🔢 **Quantidade:** {quantidade}\n"
                f"💰 **Valor total:** {valor_texto}"),
            color=discord.Color.green(),
            timestamp=datetime.now(timezone.utc))
        embed.set_footer(text=f"Registrado por {interaction.user.display_name} • Xadrez New")
        await canal.send(embed=embed)
        await interaction.response.send_message(
            f"✅ Venda de {self.item.lower()} registrada no canal {canal.mention}! 📊",
            ephemeral=True)


class VendasPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def _abrir(self, interaction, item, emoji):
        if not _pode_registrar_venda(interaction.user):
            await interaction.response.send_message(
                "Você não tem permissão para registrar venda. 🔒", ephemeral=True)
            return
        await interaction.response.send_modal(VendaModal(item, emoji))

    @discord.ui.button(label="Êxtase", emoji="💊",
                       style=discord.ButtonStyle.primary, custom_id="venda_extase")
    async def extase(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._abrir(interaction, "Êxtase", "💊")

    @discord.ui.button(label="Colete", emoji="🦺",
                       style=discord.ButtonStyle.primary, custom_id="venda_colete")
    async def colete(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._abrir(interaction, "Colete", "🦺")


@bot.tree.command(name="painel-vendas", description="Coloca o painel de registrar venda no canal 📊vendas-relatório (só a equipe)")
async def painel_vendas(interaction: discord.Interaction):
    if not is_ticket_staff(interaction.user):
        await interaction.response.send_message(
            "Só a equipe do ticket pode colocar o painel de vendas. 🔒", ephemeral=True)
        return
    canal = _canal_vendas(interaction.guild)
    if not canal:
        await interaction.response.send_message(
            "Não achei o canal 📊vendas-relatório no servidor. Crie um canal com esse nome e tente de novo. 👀",
            ephemeral=True)
        return
    embed = discord.Embed(
        title="📊 Registrar venda",
        description=("Toque no item vendido para registrar. 💊🦺\n\n"
                     "Você vai colocar **quem vendeu**, **pra quem vendeu**, "
                     "a **quantidade** e o **valor total**."),
        color=discord.Color.green())
    await canal.send(embed=embed, view=VendasPanelView())
    await _responder(interaction, f"✅ Painel de vendas colocado no canal {canal.mention}!")

# ---------- Dinheiro sujo / itens colocados ----------
def _canal_itens_colocados(guild):
    for canal in guild.text_channels:
        if _canal_limpo(canal.name) == "itenscolocados":
            return canal
    return None


class DinheiroSujoModal(discord.ui.Modal, title="💵 Dinheiro sujo depositado"):
    quantidade = discord.ui.TextInput(
        label="Quantidade depositada no baú",
        placeholder="Ex.: 50000", max_length=20)

    async def on_submit(self, interaction: discord.Interaction):
        texto = self.quantidade.value.strip()
        try:
            numero = int(texto.replace(".", "").replace(",", "").replace(" ", ""))
            if numero <= 0:
                raise ValueError
            quantidade_texto = f"{numero:,}".replace(",", ".")
        except ValueError:
            await interaction.response.send_message(
                "A quantidade precisa ser um número maior que zero. 👀", ephemeral=True)
            return
        canal = _canal_itens_colocados(interaction.guild)
        if not canal:
            await interaction.response.send_message(
                "Não achei o canal 📥itens-colocados no servidor. 👀", ephemeral=True)
            return
        embed = discord.Embed(
            title="💵 Dinheiro sujo depositado",
            description=(
                f"👤 **Quem depositou:** {interaction.user.mention}\n"
                f"🔢 **Quantidade:** {quantidade_texto}"),
            color=discord.Color.green(),
            timestamp=datetime.now(timezone.utc))
        if interaction.user.display_avatar:
            embed.set_thumbnail(url=interaction.user.display_avatar.url)
        embed.set_footer(text="Xadrez New")
        await canal.send(embed=embed)
        await interaction.response.send_message(
            f"✅ Dinheiro sujo registrado no canal {canal.mention}! 💵", ephemeral=True)


class DinheiroSujoPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Dinheiro sujo", emoji="💵",
                       style=discord.ButtonStyle.primary, custom_id="dinheiro_sujo_abrir")
    async def abrir(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not _pode_registrar_venda(interaction.user):
            await interaction.response.send_message(
                "Você não tem permissão para registrar dinheiro sujo. 🔒", ephemeral=True)
            return
        await interaction.response.send_modal(DinheiroSujoModal())


@bot.tree.command(name="limpar", description="Limpa as mensagens deste canal, sem apagar os painéis do Rei (só a equipe)")
async def limpar_cmd(interaction: discord.Interaction):
    if not is_ticket_staff(interaction.user):
        await interaction.response.send_message(
            "Só Adm, Líder, Gerente, Gerente de Farme ou Recrutador podem limpar o canal.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    canal = interaction.channel
    # Painéis do Rei: mensagens dele com botão, e mensagens fixadas
    def _eh_painel(m):
        if m.pinned:
            return True
        if m.author.id == bot.user.id and m.components:
            return True
        return False
    apagadas = 0
    try:
        async for m in canal.history(limit=500):
            if _eh_painel(m):
                continue
            try:
                await m.delete()
                apagadas += 1
            except Exception:
                pass
    except Exception as e:
        print(f"Erro ao limpar #{canal.name}: {e}")
    print(f"Canal #{canal.name} limpo por {interaction.user}: {apagadas} mensagens apagadas, painéis mantidos")
    try:
        await interaction.followup.send(f"🧹 Canal limpo! Apaguei {apagadas} mensagens e mantive os painéis.", ephemeral=True)
    except Exception:
        pass


@bot.tree.command(name="painel-dinheiro-sujo", description="Coloca e fixa o painel de dinheiro sujo no canal 📥itens-colocados (só a equipe)")
async def painel_dinheiro_sujo(interaction: discord.Interaction):
    if not is_ticket_staff(interaction.user):
        await interaction.response.send_message(
            "Só a equipe do ticket pode colocar o painel de dinheiro sujo. 🔒", ephemeral=True)
        return
    canal = _canal_itens_colocados(interaction.guild)
    if not canal:
        await interaction.response.send_message(
            "Não achei o canal 📥itens-colocados no servidor. Crie um canal com esse nome e tente de novo. 👀",
            ephemeral=True)
        return
    embed = discord.Embed(
        title="💵 Dinheiro sujo",
        description=("Clique no botão abaixo e coloque a quantidade "
                     "que você depositou no baú. 💵"),
        color=discord.Color.gold())
    mensagem = await canal.send(embed=embed, view=DinheiroSujoPanelView())
    try:
        await mensagem.pin(reason="Painel de dinheiro sujo")
    except Exception as e:
        print(f"Não consegui fixar o painel de dinheiro sujo: {e}")
    await _responder(interaction, f"✅ Painel de dinheiro sujo colocado e fixado no canal {canal.mention}!")


# ---------- Música no chat de voz ----------
# Todo mundo pode pedir: a pessoa entra num chat de voz, usa
# /tocar com o nome da música, nome da banda, nome da playlist
# ou o link (de música ou de playlist), e o Rei entra no mesmo
# chat de voz e toca. Se já estiver tocando, entra na fila.
# /parar faz o Rei parar e sair do chat de voz.
# O áudio é baixado antes de tocar: tocar direto do link do
# YouTube dá erro 403 e o Rei saía da call sozinho.
_fila_musica = {}   # guild_id -> [(titulo, pagina), ...]
_tocando_agora = {}  # guild_id -> (titulo, pagina)
_volume_musica = {}  # guild_id -> volume (0.0 a 1.0, padrão 1.0)

# A biblioteca de voz (opus) precisa ser carregada na mão em
# alguns servidores; tenta os caminhos mais comuns.
if not discord.opus.is_loaded():
    for _caminho_opus in ("libopus.so.0", "libopus.so", "opus"):
        try:
            discord.opus.load_opus(_caminho_opus)
            break
        except Exception:
            pass


def _buscar_musicas(pedido):
    """Procura e devolve [(titulo, pagina), ...] ou [].

    Nome de música/banda/playlist: acha a primeira música.
    Link de playlist: devolve as músicas da playlist (até 25).
    """
    opcoes = {
        "format": "bestaudio/best",
        "quiet": True,
        "no_warnings": True,
        "default_search": "ytsearch1",
        "socket_timeout": 20,
        "extract_flat": "in_playlist",
        "playlistend": 25,
    }
    buscas = [pedido]
    if not pedido.lower().startswith(("http://", "https://")):
        buscas.append(f"scsearch1:{pedido}")
    for busca in buscas:
        try:
            with yt_dlp.YoutubeDL(opcoes) as ydl:
                info = ydl.extract_info(busca, download=False)
            if not info:
                continue
            entradas = [e for e in (info.get("entries") or []) if e]
            if len(entradas) > 1:
                musicas = []
                for e in entradas[:25]:
                    pagina = e.get("webpage_url") or e.get("url")
                    if pagina:
                        musicas.append((e.get("title") or pedido, pagina))
                if musicas:
                    return musicas
                continue
            if entradas:
                info = entradas[0]
            pagina = info.get("webpage_url") or info.get("original_url")
            if pagina:
                return [(info.get("title") or pedido, pagina)]
            if info.get("url") and info.get("_type") == "url":
                resolvido = _buscar_musicas(info["url"])
                if resolvido:
                    return resolvido
        except Exception as e:
            print(f"Não consegui buscar a música '{busca}': {e}")
    return []


def _pegar_link_do_audio(pagina, titulo=""):
    """Pega o link direto do som, sem baixar arquivo nenhum.

    Devolve (titulo, link_do_audio) ou None. O Rei toca direto
    desse link. O YouTube às vezes bloqueia o servidor pedindo
    login ("confirm you're not a bot"); nesses casos tenta outros
    jeitos de pegar o link e, por último, procura a mesma música
    no SoundCloud pelo nome.
    """
    tentativas = [
        ("normal", pagina),
        ("youtube", pagina),
        ("soundcloud", titulo),
    ]
    for tipo, alvo in tentativas:
        if not alvo:
            continue
        opcoes = {
            "format": "bestaudio/best",
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "socket_timeout": 30,
        }
        if tipo == "youtube":
            opcoes["extractor_args"] = {
                "youtube": {"player_client": ["android", "ios", "tv", "web_safari"]}}
            busca = alvo
        elif tipo == "soundcloud":
            busca = f"scsearch1:{alvo}"
        else:
            busca = alvo
        try:
            with yt_dlp.YoutubeDL(opcoes) as ydl:
                info = ydl.extract_info(busca, download=False)
                if info and info.get("entries"):
                    info = info["entries"][0]
            link = info.get("url") if info else None
            if link:
                return info.get("title") or titulo or pagina, link
        except Exception as e:
            print(f"Não consegui pegar o som de '{busca}': {type(e).__name__}: {e}")
    return None


def _tocar_proxima(guild):
    """Agenda tocar a próxima música da fila; se acabou, o Rei sai.

    Pode ser chamado de fora do loop principal (quando uma música
    termina), por isso agenda do jeito seguro entre tarefas.
    """
    asyncio.run_coroutine_threadsafe(_tocar_proxima_async(guild), bot.loop)


async def _tocar_proxima_async(guild):
    voz = guild.voice_client
    if not voz or not voz.is_connected():
        _tocando_agora.pop(guild.id, None)
        return
    fila = _fila_musica.get(guild.id, [])
    if not fila:
        _tocando_agora.pop(guild.id, None)
        await voz.disconnect()
        return
    titulo, pagina = fila.pop(0)
    achou = await asyncio.to_thread(_pegar_link_do_audio, pagina, titulo)
    if not achou:
        print(f"Não consegui pegar o som da música: {titulo}")
        await _tocar_proxima_async(guild)
        return
    titulo, link_do_audio = achou
    _tocando_agora[guild.id] = (titulo, pagina)
    # FFmpegOpusAudio: quem monta o som é o ffmpeg, sem precisar
    # da biblioteca opus do servidor (que faltava e fazia o Rei
    # entrar na call e sair logo em seguida, sem tocar).
    # Toca direto do link, sem baixar arquivo nenhum.
    fonte = discord.FFmpegOpusAudio(
        link_do_audio,
        executable=imageio_ffmpeg.get_ffmpeg_exe(),
        before_options="-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
        options=f"-vn -filter:a volume={_volume_musica.get(guild.id, 1.0):.2f}")
    def _terminou(erro):
        if erro:
            print(f"Erro tocando música no servidor {guild.name}: {type(erro).__name__}: {erro}")
        _tocar_proxima(guild)
    try:
        voz.play(fonte, after=_terminou)
    except Exception as e:
        print(f"Erro ao começar a tocar no servidor {guild.name}: {type(e).__name__}: {e}")
        await _tocar_proxima_async(guild)
        return
    print(f"Tocando no servidor {guild.name}: {titulo}")


@bot.tree.command(name="tocar", description="Toca música no chat de voz onde você está: nome da música, da banda, da playlist ou link")
@app_commands.describe(musica="Nome da música, da banda, da playlist ou link")
async def tocar_cmd(interaction: discord.Interaction, musica: str):
    estado = interaction.user.voice
    if not estado or not estado.channel:
        await interaction.response.send_message(
            "Entra primeiro num chat de voz, depois usa o /tocar. 🎧", ephemeral=True)
        return
    canal_voz = estado.channel
    await interaction.response.defer(ephemeral=True)
    achou = await asyncio.to_thread(_buscar_musicas, musica)
    if not achou:
        await interaction.followup.send(
            "Não achei essa música. Tenta o nome da música, da banda, da playlist ou manda o link. 👀",
            ephemeral=True)
        return
    voz = interaction.guild.voice_client
    try:
        if voz and voz.is_connected():
            if voz.channel.id != canal_voz.id:
                await voz.move_to(canal_voz)
        else:
            voz = await canal_voz.connect()
    except Exception as e:
        print(f"Não consegui entrar no chat de voz {canal_voz.name}: {e}")
        await interaction.followup.send(
            "Não consegui entrar nesse chat de voz. Confere se o Rei tem permissão de conectar e falar nele. 🔒",
            ephemeral=True)
        return
    fila = _fila_musica.setdefault(interaction.guild.id, [])
    fila.extend(achou)
    titulo = achou[0][0]
    if voz.is_playing() or voz.is_paused():
        if len(achou) > 1:
            texto = f"🎵 Playlist com {len(achou)} músicas entrou na fila."
        else:
            texto = f"🎵 **{titulo}** entrou na fila, na posição {len(fila)}."
        await interaction.followup.send(texto, ephemeral=True)
    else:
        _tocar_proxima(interaction.guild)
        if len(achou) > 1:
            texto = f"🎵 Tocando a playlist ({len(achou)} músicas), começando por: **{titulo}**"
        else:
            texto = f"🎵 Tocando agora: **{titulo}**"
        await interaction.followup.send(texto, ephemeral=True)


@bot.tree.command(name="parar", description="Para a música e o Rei sai do chat de voz")
async def parar_cmd(interaction: discord.Interaction):
    voz = interaction.guild.voice_client if interaction.guild else None
    if not voz or not voz.is_connected():
        await interaction.response.send_message(
            "O Rei não está tocando música agora. 🎧", ephemeral=True)
        return
    _fila_musica[interaction.guild.id] = []
    _tocando_agora.pop(interaction.guild.id, None)
    voz.stop()
    await voz.disconnect()
    await interaction.response.send_message("⏹️ Música parada. O Rei saiu do chat de voz.", ephemeral=True)

@bot.tree.command(name="volume", description="Aumenta ou diminui o volume da música (0 a 100)")
@app_commands.describe(numero="Volume de 0 (sem som) a 100 (máximo)")
async def volume_cmd(interaction: discord.Interaction, numero: int):
    if numero < 0 or numero > 100:
        await interaction.response.send_message(
            "O volume vai de 0 a 100. Tenta de novo. 🔊", ephemeral=True)
        return
    _volume_musica[interaction.guild.id] = numero / 100
    voz = interaction.guild.voice_client if interaction.guild else None
    atual = _tocando_agora.get(interaction.guild.id)
    if voz and voz.is_connected() and voz.is_playing() and atual:
        # Recomeça a música atual já no volume novo.
        fila = _fila_musica.setdefault(interaction.guild.id, [])
        fila.insert(0, atual)
        voz.stop()
    await interaction.response.send_message(
        f"🔊 Volume da música: {numero}", ephemeral=True)


# ---------- Aniversários ----------
# Todo mundo cadastra o próprio aniversário pelo botão no canal
# 🎂aniversários. Os cadastros ficam nas mensagens desse canal,
# sem o Rei criar nenhum canal ou aba para isso.
_aniversarios = {}          # (guild_id, user_id) -> (dia, mes, ano)
_parabens_enviados = set()  # (guild_id, user_id, ano)


def _agora_brasil():
    return datetime.now(timezone.utc) - timedelta(hours=3)


def _canal_aniversarios(guild):
    for canal in guild.text_channels:
        if _canal_limpo(canal.name) == "aniversarios":
            return canal
    return None


def _embed_cadastro(membro, dia, mes, ano):
    embed = discord.Embed(
        title="🎉🎂 Aniversário cadastrado! 🎂🎉",
        description=(
            "🎈🎊🎈🎊🎈🎊🎈🎊🎈\n\n"
            f"🥳 {membro.mention} cadastrou o aniversário!\n\n"
            f"📅 **Data:** {dia:02d}/{mes:02d}/{ano}\n\n"
            "🎁 À meia-noite do dia, tem parabéns aqui! 🎉"),
        color=discord.Color.from_rgb(255, 105, 180),
        timestamp=datetime.now(timezone.utc))
    if membro.display_avatar:
        embed.set_thumbnail(url=membro.display_avatar.url)
    embed.set_footer(text=f"🎂 {dia:02d}/{mes:02d}/{ano} • Xadrez New")
    return embed


async def _carregar_aniversarios():
    for guild in bot.guilds:
        canal = _canal_aniversarios(guild)
        if canal:
            try:
                async for msg in canal.history(limit=500, oldest_first=True):
                    for embed in msg.embeds:
                        texto = embed.description or ""
                        mencao = re.search(r"<@(\d+)>", texto)
                        if not mencao:
                            continue
                        user_id = int(mencao.group(1))
                        if embed.title and "Aniversário cadastrado" in embed.title:
                            data = re.search(r"(\d{2})/(\d{2})/(\d{4})", texto)
                            if data:
                                _aniversarios[(guild.id, user_id)] = (
                                    int(data.group(1)), int(data.group(2)), int(data.group(3)))
                        elif embed.title and "FELIZ ANIVERSÁRIO" in embed.title and embed.timestamp:
                            _parabens_enviados.add((guild.id, user_id, embed.timestamp.year))
            except Exception as e:
                print(f"Não consegui ler os aniversários de {guild.name}: {e}")
        # Apaga o canal dados-rei antigo, porque o Rei não deve
        # criar nenhum canal ou aba para aniversários.
        for canal_dados in list(guild.text_channels):
            if _canal_limpo(canal_dados.name) != "dadosrei":
                continue
            try:
                await canal_dados.delete(reason="O Rei não cria canal para aniversários")
                print(f"Canal dados-rei apagado em {guild.name}")
            except Exception as e:
                print(f"Não consegui apagar o dados-rei de {guild.name}: {e}")
    print(f"Aniversários cadastrados: {len(_aniversarios)}")


class AniversarioModal(discord.ui.Modal, title="🎂 Meu aniversário"):
    dia = discord.ui.TextInput(label="Dia", placeholder="Exemplo: 25", max_length=2)
    mes = discord.ui.TextInput(label="Mês", placeholder="Exemplo: 12", max_length=2)
    ano = discord.ui.TextInput(label="Ano", placeholder="Exemplo: 2000", max_length=4)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            dia, mes, ano = int(self.dia.value), int(self.mes.value), int(self.ano.value)
            date(ano, mes, dia)
            if ano < 1900 or ano > _agora_brasil().year:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(
                "Essa data não existe. Confira o dia, o mês e o ano. 👀", ephemeral=True)
            return
        canal = _canal_aniversarios(interaction.guild)
        if not canal:
            await interaction.response.send_message(
                "Não achei o canal 🎂aniversários no servidor. 👀", ephemeral=True)
            return
        _aniversarios[(interaction.guild.id, interaction.user.id)] = (dia, mes, ano)
        await canal.send(embed=_embed_cadastro(interaction.user, dia, mes, ano))
        await interaction.response.send_message(
            f"🎂✨ Prontinho! Seu aniversário foi cadastrado: **{dia:02d}/{mes:02d}/{ano}** 🎉\n"
            "À meia-noite do dia, o Rei manda os parabéns aqui! 🥳🎈", ephemeral=True)


class AniversarioPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Cadastrar meu aniversário", emoji="🎂",
                       style=discord.ButtonStyle.primary, custom_id="cadastrar_aniversario")
    async def cadastrar(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(AniversarioModal())


@bot.tree.command(name="painel-aniversario", description="Coloca o painel de cadastro de aniversário no canal 🎂aniversários (só a equipe)")
async def painel_aniversario(interaction: discord.Interaction):
    if not is_ticket_staff(interaction.user):
        await interaction.response.send_message(
            "Só a equipe do ticket pode colocar o painel de aniversário. 🔒", ephemeral=True)
        return
    canal = _canal_aniversarios(interaction.guild)
    if not canal:
        await interaction.response.send_message(
            "Não achei o canal 🎂aniversários no servidor. Crie um canal com esse nome e tente de novo. 👀",
            ephemeral=True)
        return
    embed = discord.Embed(
        title="🎂 Cadastre seu aniversário! 🎉",
        description=("🎈🎊🎈🎊🎈🎊🎈🎊🎈\n\n"
                     "Toque no botão abaixo e coloque seu **dia, mês e ano**. 🥳\n\n"
                     "À meia-noite do seu dia, o Rei manda os parabéns aqui! 🎁🎂"),
        color=discord.Color.from_rgb(255, 105, 180))
    await canal.send(embed=embed, view=AniversarioPanelView())
    await _responder(interaction, f"✅ Painel de aniversário colocado no canal {canal.mention}!")


async def _limpar_canal_mantendo_paineis(canal):
    apagadas = 0
    async for m in canal.history(limit=500):
        if m.pinned or (bot.user and m.author.id == bot.user.id and m.components):
            continue
        try:
            await m.delete()
            apagadas += 1
        except Exception:
            pass
    return apagadas


_vendas_limpeza_feita = set()


@tasks.loop(minutes=1)
async def _limpar_vendas_segunda():
    agora = _agora_brasil()
    if agora.weekday() != 0 or agora.hour != 0:  # segunda-feira à meia-noite
        return
    chave = agora.date().isoformat()
    if chave in _vendas_limpeza_feita:
        return
    _vendas_limpeza_feita.add(chave)
    for guild in bot.guilds:
        for canal in guild.text_channels:
            if _canal_limpo(canal.name) == "vendasrelatorio":
                try:
                    # Ranking da semana antes de limpar: quem vendeu mais quantidade
                    totais = {}
                    async for m in canal.history(limit=500):
                        for embed in m.embeds:
                            if not embed.title or "Venda registrada" not in embed.title:
                                continue
                            desc = embed.description or ""
                            quem = re.search(r"Quem vendeu:\*\*\s*(.+)", desc)
                            qtd = re.search(r"Quantidade:\*\*\s*([\d\.]+)", desc)
                            val = re.search(r"Valor total:\*\*\s*R\$\s*([\d\.]+,\d{2})", desc)
                            if quem and qtd:
                                nome = quem.group(1).strip()
                                q, v = totais.get(nome, (0, 0.0))
                                v += float(val.group(1).replace(".", "").replace(",", ".")) if val else 0.0
                                totais[nome] = (q + int(qtd.group(1).replace(".", "")), v)
                    if totais:
                        ordenado = sorted(totais.items(), key=lambda x: -x[1][0])[:5]
                        medalhas = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
                        def _brl(v):
                            return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
                        linhas_rank = [
                            f"{medalhas[i]} {nome} - {qtd} vendidos - {_brl(v)}"
                            for i, (nome, (qtd, v)) in enumerate(ordenado)]
                        embed_rank = discord.Embed(
                            title="🏆 Ranking da semana 🏆",
                            description=("⭐ Quem mais se destacou vendendo:\n\n"
                                         + "\n".join(linhas_rank)
                                         + "\n\nParabéns a todos! 💛♟️"),
                            color=discord.Color.gold())
                        embed_rank.set_footer(text="Equipe Xadrez New")
                        canal_rank = None
                        for c in guild.text_channels:
                            if _canal_limpo(c.name) == "rankdevendas":
                                canal_rank = c
                                break
                        if canal_rank:
                            arquivo_rank = None
                            try:
                                from PIL import Image, ImageDraw, ImageFont
                                import os as _os
                                W = 1000
                                H = 300 + len(linhas_rank) * 85 + 80
                                img = Image.new("RGB", (W, H), (12, 12, 16))
                                d = ImageDraw.Draw(img)
                                _lp = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "logo-xadrez.jpg")
                                if _os.path.exists(_lp):
                                    img.paste(Image.open(_lp).convert("RGB").resize((220, 220)), (40, 30))
                                    d = ImageDraw.Draw(img)
                                def _fonte(tam, negrito=False):
                                    nome_f = "DejaVuSans-Bold.ttf" if negrito else "DejaVuSans.ttf"
                                    caminho = "/usr/share/fonts/truetype/dejavu/" + nome_f
                                    return ImageFont.truetype(caminho, tam) if _os.path.exists(caminho) else ImageFont.load_default()
                                d.text((290, 80), "Ranking da semana", font=_fonte(44, True), fill=(255, 210, 0))
                                d.text((290, 145), "Quem mais vendeu", font=_fonte(28), fill=(220, 220, 230))
                                d.text((290, 190), "Xadrez New", font=_fonte(28), fill=(170, 170, 185))
                                y = 300
                                for linha in linhas_rank:
                                    d.rounded_rectangle([40, y - 12, W - 40, y + 52], 16, fill=(32, 32, 42))
                                    d.text((65, y), linha[:52], font=_fonte(32), fill=(255, 255, 255))
                                    y += 85
                                d.rounded_rectangle([15, 15, W - 15, H - 15], 24, outline=(255, 200, 0), width=4)
                                buf = io.BytesIO()
                                img.save(buf, format="PNG")
                                buf.seek(0)
                                arquivo_rank = discord.File(buf, filename="ranking-da-semana.png")
                            except Exception as e:
                                print(f"Não consegui fazer a imagem do ranking: {e}")
                            if arquivo_rank:
                                await canal_rank.send(file=arquivo_rank)
                            else:
                                await canal_rank.send(embed=embed_rank)
                        else:
                            print("Canal rank-de-vendas não encontrado para o ranking")
                    n = await _limpar_canal_mantendo_paineis(canal)
                    print(f"Limpeza de segunda no #{canal.name}: {n} mensagens apagadas, painel mantido")
                except Exception as e:
                    print(f"Erro na limpeza de segunda do #{canal.name}: {e}")


@tasks.loop(minutes=1)
async def _checar_aniversarios():
    agora = _agora_brasil()
    hoje = agora.date()
    for (guild_id, user_id), (dia, mes, ano) in list(_aniversarios.items()):
        if (dia, mes) != (hoje.day, hoje.month):
            continue
        if (guild_id, user_id, hoje.year) in _parabens_enviados:
            continue
        guild = bot.get_guild(guild_id)
        if not guild:
            continue
        canal = _canal_aniversarios(guild)
        if not canal:
            continue
        membro = guild.get_member(user_id)
        nome = membro.mention if membro else f"<@{user_id}>"
        embed = discord.Embed(
            title="🎉🎂 FELIZ ANIVERSÁRIO! 🎂🎉",
            description=(
                "🎈🎊🎈🎊🎈🎊🎈🎊🎈\n\n"
                f"🥳 Hoje é o dia de {nome}! 🥳\n\n"
                "🎁 Que o seu dia seja cheio de alegria,\n"
                "🍰 bolo, presentes e muita festa! 🎁\n\n"
                "💛 A equipe do **Xadrez New** deseja\n"
                "muita saúde, felicidade e sucesso! ✨\n\n"
                "♟️ Que venham muitas vitórias\n"
                "dentro e fora do tabuleiro! 🏆\n\n"
                "🎂🍰🧁🎈🎉🎊🎁🥳"),
            color=discord.Color.from_rgb(255, 105, 180),
            timestamp=datetime.now(timezone.utc))
        if membro and membro.display_avatar:
            embed.set_thumbnail(url=membro.display_avatar.url)
        embed.set_footer(text="Equipe Xadrez New")
        try:
            await canal.send(content=f"🎉 {nome} 🎉", embed=embed)
            _parabens_enviados.add((guild_id, user_id, hoje.year))
            print(f"Parabéns enviados para {user_id} em {guild.name}")
        except Exception as e:
            print(f"Não consegui mandar parabéns para {user_id}: {e}")


@bot.tree.command(name="remover-aniversario", description="Remove o aniversário cadastrado de uma pessoa (só a equipe do ticket)")
@app_commands.describe(pessoa="A pessoa para remover o aniversário")
async def remover_aniversario(interaction: discord.Interaction, pessoa: discord.Member):
    if not is_ticket_staff(interaction.user):
        await interaction.response.send_message(
            "Só a equipe do ticket pode remover aniversário. 🔒", ephemeral=True)
        return
    if _aniversarios.pop((interaction.guild.id, pessoa.id), None) is None:
        await interaction.response.send_message(
            f"{pessoa.mention} não tem aniversário cadastrado. 👀", ephemeral=True)
        return
    canal = _canal_aniversarios(interaction.guild)
    if canal:
        try:
            async for msg in canal.history(limit=500):
                if any(e.title and "Aniversário cadastrado" in e.title
                       and f"<@{pessoa.id}>" in (e.description or "") for e in msg.embeds):
                    await msg.delete()
        except Exception as e:
            print(f"Não consegui apagar o cadastro de {pessoa.id}: {e}")
    await _responder(interaction, f"✅ Aniversário de {pessoa.mention} removido.")


@bot.tree.command(name="aniversarios", description="Mostra os aniversários cadastrados (só a equipe do ticket)")
async def listar_aniversarios(interaction: discord.Interaction):
    if not is_ticket_staff(interaction.user):
        await interaction.response.send_message(
            "Só a equipe do ticket pode ver a lista de aniversários. 🔒", ephemeral=True)
        return
    itens = [(dia, mes, ano, user_id) for (guild_id, user_id), (dia, mes, ano) in _aniversarios.items()
             if guild_id == interaction.guild.id]
    if not itens:
        await interaction.response.send_message(
            "Ainda não tem nenhum aniversário cadastrado. 🎂", ephemeral=True)
        return
    hoje = _agora_brasil().date()
    def _ordem(item):
        dia, mes, ano, _ = item
        try:
            proximo = date(hoje.year, mes, dia)
        except ValueError:
            proximo = date(hoje.year, mes, 28)
        if proximo < hoje:
            try:
                proximo = date(hoje.year + 1, mes, dia)
            except ValueError:
                proximo = date(hoje.year + 1, mes, 28)
        return proximo
    linhas = [f"🎂 **{dia:02d}/{mes:02d}/{ano}** — <@{user_id}>"
              for dia, mes, ano, user_id in sorted(itens, key=_ordem)]
    embed = discord.Embed(title="🎂 Aniversários cadastrados",
                          description="\n".join(linhas[:50]),
                          color=discord.Color.from_rgb(255, 105, 180))
    await interaction.response.send_message(embed=embed, ephemeral=True)



# As respostas de TODOS os comandos e painéis somem sozinhas depois
# de 3 segundos: ninguém precisa ver essas mensagens, nem quem usou.
# Os painéis, avisos, aniversários, vendas e encomendas ficam normal.
# Só não apaga: botão que abre janelinha (a resposta é a janelinha)
# e o botão de entregue (ele edita a mensagem do pedido).
_BOTOES_QUE_NAO_APAGAM = {
    "encomenda_extase", "encomenda_colete", "encomenda_entregue",
    "venda_extase", "venda_colete", "cadastrar_aniversario", "ausencia_abrir", "assumir_ticket", "dinheiro_sujo_abrir",
    # Botões que ficam num painel ou dentro do ticket: apagar a
    # "resposta original" apagaria o próprio painel/mensagem do botão.
    "abrir_ticket", "fechar_ticket", "pedir_set_btn", "pedir_ajuda_btn", "ticket_opcao",
}


async def _apagar_resposta(interaction):
    await asyncio.sleep(3)
    try:
        await interaction.delete_original_response()
    except Exception:
        pass


@bot.event
async def on_app_command_completion(interaction, command):
    asyncio.create_task(_apagar_resposta(interaction))


@bot.event
async def on_interaction(interaction):
    if interaction.type in (discord.InteractionType.component,
                            discord.InteractionType.modal_submit):
        custom_id = (interaction.data or {}).get("custom_id", "")
        if custom_id not in _BOTOES_QUE_NAO_APAGAM:
            asyncio.create_task(_apagar_resposta(interaction))

if __name__ == "__main__":
    if not TOKEN:
        print("❌ Falta o DISCORD_TOKEN. Copie .env.example para .env e preencha o token.")
        raise SystemExit(1)
    bot.run(TOKEN)
