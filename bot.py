import asyncio
import os
import discord
from discord.ext import commands
from dotenv import load_dotenv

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
TICKET_CHANNEL_NAME = os.getenv("TICKET_CHANNEL_NAME", "pedir-set")
MEMBER_ROLE_NAME = os.getenv("MEMBER_ROLE_NAME", "Membro")

intents = discord.Intents.default()
intents.members = True  # obrigatório: ative "Server Members Intent" no portal
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)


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


@bot.event
async def on_ready():
    print(f"✅ Bot online como {bot.user} (ID: {bot.user.id})")
    print(f"Servidores: {len(bot.guilds)}")
    try:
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


@bot.tree.command(name="pedir-membro", description="Pede o cargo Membro — só funciona no canal pedir-set")
async def pedir_membro(interaction: discord.Interaction):
    # Só funciona no canal pedir-set
    if not interaction.channel or interaction.channel.name != TICKET_CHANNEL_NAME:
        await interaction.response.send_message(
            f"Use esse comando só no canal #{TICKET_CHANNEL_NAME}.",
            ephemeral=True,
        )
        return

    member = interaction.user
    role = discord.utils.get(interaction.guild.roles, name=MEMBER_ROLE_NAME)
    if not role:
        await interaction.response.send_message(
            f"O cargo '{MEMBER_ROLE_NAME}' ainda não existe no servidor.",
            ephemeral=True,
        )
        return
    if role in member.roles:
        await interaction.response.send_message(
            "Você já tem o cargo Membro! 🎉",
            ephemeral=True,
        )
        return

    # Evita abrir 2 tickets para a mesma pessoa
    ticket_name = f"ticket-{member.name.lower().replace(' ', '-')}"[:90]
    existing = discord.utils.get(interaction.guild.text_channels, name=ticket_name)
    if existing:
        await interaction.response.send_message(
            f"Você já tem um ticket aberto: {existing.mention}",
            ephemeral=True,
        )
        return

    # Canal privado: só a pessoa e a moderação veem
    overwrites = {
        interaction.guild.default_role: discord.PermissionOverwrite(read_messages=False),
        member: discord.PermissionOverwrite(read_messages=True, send_messages=True),
        interaction.guild.me: discord.PermissionOverwrite(read_messages=True, send_messages=True),
    }
    try:
        ticket = await interaction.guild.create_text_channel(
            ticket_name, overwrites=overwrites,
            topic=f"Pedido de cargo {MEMBER_ROLE_NAME} de {member} (ID: {member.id})",
            reason=f"Ticket de {member} pedindo o cargo {MEMBER_ROLE_NAME}",
        )
    except Exception as e:
        print(f"Erro ao criar ticket para {member}: {e}")
        await interaction.response.send_message(
            "Não consegui criar seu ticket. Avise um moderador.",
            ephemeral=True,
        )
        return

    await ticket.send(
        f"Olá, {member.mention}! 🎫\n\n"
        f"Você pediu o cargo **{MEMBER_ROLE_NAME}**.\n"
        f"Um moderador vai analisar aqui mesmo.\n\n"
        f"Moderadores: para aprovar, digitem `/aprovar-membro` aqui dentro "
        f"e escolham a pessoa. Para fechar sem aprovar, `/fechar-ticket`."
    )
    await interaction.response.send_message(
        f"Ticket criado! Fala com a moderação aqui: {ticket.mention}",
        ephemeral=True,
    )


@bot.tree.command(name="aprovar-membro", description="Aprova o pedido e dá o cargo Membro (só moderadores)")
async def aprovar_membro(interaction: discord.Interaction, pessoa: discord.Member):
    # Só quem pode gerenciar cargos
    if not interaction.user.guild_permissions.manage_roles:
        await interaction.response.send_message(
            "Só moderadores podem aprovar.",
            ephemeral=True,
        )
        return
    role = discord.utils.get(interaction.guild.roles, name=MEMBER_ROLE_NAME)
    if not role:
        await interaction.response.send_message(
            f"O cargo '{MEMBER_ROLE_NAME}' ainda não existe no servidor.",
            ephemeral=True,
        )
        return
    try:
        await pessoa.add_roles(role, reason=f"Aprovado por {interaction.user} no ticket")
    except Exception as e:
        print(f"Erro ao dar o cargo {MEMBER_ROLE_NAME} para {pessoa}: {e}")
        await interaction.response.send_message(
            "Não consegui dar o cargo. Veja se o cargo do Rei está acima do Membro na lista de cargos.",
            ephemeral=True,
        )
        return
    await interaction.response.send_message(
        f"✅ {pessoa.mention} agora tem o cargo **{MEMBER_ROLE_NAME}**!"
    )
    # Fecha o ticket onde o comando foi usado, se for um ticket
    if interaction.channel and interaction.channel.name.startswith("ticket-"):
        await interaction.channel.send("Fechando este ticket em 5 segundos...")
        await asyncio.sleep(5)
        try:
            await interaction.channel.delete(reason="Pedido aprovado")
        except Exception as e:
            print(f"Erro ao fechar ticket: {e}")


@bot.tree.command(name="fechar-ticket", description="Fecha este ticket sem aprovar")
async def fechar_ticket(interaction: discord.Interaction):
    if not interaction.channel or not interaction.channel.name.startswith("ticket-"):
        await interaction.response.send_message(
            "Esse comando só funciona dentro de um ticket.",
            ephemeral=True,
        )
        return
    if not interaction.user.guild_permissions.manage_roles:
        await interaction.response.send_message(
            "Só moderadores podem fechar o ticket.",
            ephemeral=True,
        )
        return
    await interaction.response.send_message("Fechando este ticket em 5 segundos...")
    await asyncio.sleep(5)
    try:
        await interaction.channel.delete(reason="Ticket fechado por moderador")
    except Exception as e:
        print(f"Erro ao fechar ticket: {e}")


if __name__ == "__main__":
    if not TOKEN:
        print("❌ Falta o DISCORD_TOKEN. Copie .env.example para .env e preencha o token.")
        raise SystemExit(1)
    bot.run(TOKEN)
