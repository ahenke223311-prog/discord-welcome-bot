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



if __name__ == "__main__":
    if not TOKEN:
        print("❌ Falta o DISCORD_TOKEN. Copie .env.example para .env e preencha o token.")
        raise SystemExit(1)
    bot.run(TOKEN)
