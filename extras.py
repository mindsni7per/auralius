"""
extras.py: Chat Rewards quick setup, daily, and the shop.

Loaded by bot.py just before bot.run(TOKEN):

    import extras
    bot.run(TOKEN)

It reuses everything in the running bot.py (db, save, cr_cfg, the bot object...)
through the __main__ namespace, so it must be imported from bot.py itself.
It replaces the older daily, shop and credits setup commands at startup.
"""

import asyncio
import random
import sys
import time
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands

M = sys.modules["__main__"]  # the running bot.py

bot = M.bot
db, save = M.db, M.save
cr_cfg, cr_balance, cr_add, cr_fmt = M.cr_cfg, M.cr_balance, M.cr_add, M.cr_fmt
is_staff, sb, GOLD = M.is_staff, M.sb, M.GOLD
_gold_box = M._gold_box


# ---------- small helpers ----------

def card(title, lines=(), accent=GOLD):
    body = [discord.ui.TextDisplay(f"## {title}")]
    body += [discord.ui.TextDisplay(line) for line in lines]
    return _gold_box(accent, body)


def parse_emoji(text):
    if not text:
        return None
    try:
        return discord.PartialEmoji.from_str(text)
    except Exception:
        return None


def mention_channel(cid):
    return f"<#{cid}>" if cid else "Not set"


def mention_role(rid):
    return f"<@&{rid}>" if rid else "Not set"


async def show(interaction, view):
    """Edits the message, whether or not the interaction has been acknowledged yet."""
    if interaction.response.is_done():
        await interaction.edit_original_response(view=view)
    else:
        await interaction.response.edit_message(view=view)


async def deny(interaction):
    await interaction.response.send_message("You need Manage Server to do that.", ephemeral=True)


async def log_change(guild, text):
    """Posts a line in the Chat Rewards log channel, if one is set."""
    if guild is None:
        return
    c = cr_cfg(db())
    channel = guild.get_channel(c["log"]) if c.get("log") else None
    if channel:
        try:
            await channel.send(view=card("Chat Rewards log", [text]))
        except discord.HTTPException:
            pass


# ---------- replace the older versions ----------

def _drop_top(name):
    bot.all_commands.pop(name, None)
    try:
        bot.tree.remove_command(name)
    except Exception:
        pass


def _drop_sub(group, name):
    group.all_commands.pop(name, None)
    app = getattr(group, "app_command", None)
    if app is not None:
        try:
            app.remove_command(name)
        except Exception:
            pass


_drop_top("daily")
_drop_top("shop")
_drop_sub(M.credits_group, "setup")


# ---------- Chat Rewards: earning ----------

MILESTONE = 100  # messages needed for each reward

RATES = {
    "Low": [1, 3],
    "Medium": [3, 7],
    "High": [7, 15],
}

DELETE_OPTIONS = [
    ("No Auto-Delete (default)", "Messages will not be automatically deleted", 0),
    ("Delete after 10 seconds", "Messages will be deleted after 10 seconds", 10),
    ("Delete after 30 seconds", "Messages will be deleted after 30 seconds", 30),
    ("Delete after 1 minute", "Messages will be deleted after 1 minute", 60),
    ("Delete after 5 minutes", "Messages will be deleted after 5 minutes", 300),
    ("Delete after 10 minutes", "Messages will be deleted after 10 minutes", 600),
]


def delete_label(seconds):
    for label, _, value in DELETE_OPTIONS:
        if value == (seconds or 0):
            return label
    return f"Delete after {seconds} seconds"


# Replace the old listener so rewards only come from the active channel.
try:
    bot.remove_listener(M.credits_earn, "on_message")
except Exception:
    pass


def milestone_card(c, member, amount):
    return card("💎 Milestone reached", [
        f"{member.mention} sent **{MILESTONE} messages** and earned {cr_fmt(c, amount)}.",
        f"New balance: {cr_fmt(c, cr_balance(c, member.id))}",
        "-# Keep chatting. Every 100 messages brings another reward.",
    ])


@bot.listen("on_message")
async def chat_rewards_earn(message):
    if message.author.bot or message.guild is None:
        return
    if message.content.startswith(M.guild_prefix(message.guild)):
        return
    data = db()
    c = cr_cfg(data)
    active = c.get("active")
    if active and message.channel.id != active:
        return
    counts = c.setdefault("msg_count", {})
    key = str(message.author.id)
    counts[key] = counts.get(key, 0) + 1
    if counts[key] < MILESTONE:
        save(data)
        return
    counts[key] = 0
    amount = random.randint(*c["reward"])
    cr_add(c, message.author.id, amount)
    save(data)
    try:
        await message.channel.send(view=milestone_card(c, message.author, amount))
    except discord.HTTPException:
        pass


@bot.listen("on_member_update")
async def chat_rewards_boost(before, after):
    if before.premium_since is not None or after.premium_since is None:
        return
    data = db()
    c = cr_cfg(data)
    amount = c.get("boost_reward", 250)
    cr_add(c, after.id, amount)
    save(data)
    channel = after.guild.get_channel(c["boost"]) if c.get("boost") else None
    if channel:
        try:
            await channel.send(view=card("Thank you for boosting!",
                                         [f"{after.mention} received {cr_fmt(c, amount)}."]))
        except discord.HTTPException:
            pass


# ---------- Chat Rewards: quick setup wizard ----------

STEPS = [
    {"key": "active", "kind": "channel", "title": "Active Channel",
     "question": "Which channel do members of your server chat in the most?",
     "body": "This is where Chat Rewards will reward members for chatting, so a good choice would be a "
             "public channel like **#general** or **#chat**.\n"
             "💡 **Tip:** You can add more channels later.",
     "placeholder": "Select the main channel for chatting..."},
    {"key": "rate", "kind": "rate", "title": "Reward Rates",
     "question": "How many credits should members earn every 100 messages?",
     "body": "Higher rates give bigger rewards. You can always change this later.",
     "placeholder": "Select the reward amount..."},
    {"key": "autodelete", "kind": "delete", "title": "Auto-Delete Messages",
     "question": "Would you like Chat Rewards messages to automatically delete after a certain time?",
     "body": "This can help keep your channels clean by automatically removing reward messages after "
             "the specified time period.",
     "placeholder": "Select auto-delete preference..."},
    {"key": "mod", "kind": "role", "title": "Mod Role",
     "question": "What role should be set as the mod role?",
     "body": "Anyone with this role can use management commands. Choose a trusted **@mod** or **@helper** role.",
     "placeholder": "Select the mod role..."},
    {"key": "log", "kind": "channel", "title": "Logging", "make": True,
     "question": "Where do you want Chat Rewards logs to be sent?",
     "body": "Anything changed about the bot will be logged here, so a good choice would be a **private** "
             "channel like **#logging** or **#logs**.\n"
             "Not sure? Click 'Make One for Me' and I'll make a log channel for this server.",
     "placeholder": "Select the logging channel..."},
    {"key": "boost", "kind": "channel", "title": "Boost Rewards",
     "question": "Where would you like boost rewards to be sent?",
     "body": "This is the channel where I will tell people they've been rewarded for boosting, so a good "
             "choice would be a public channel like **#general** or **#chat**.",
     "placeholder": "Select the boost rewards channel..."},
]

WIZ = {}  # user id -> {"step": int, "answers": {key: value}}


def owned(uid, fn):
    """Wraps a handler so only the person who started the setup can press its buttons."""
    async def callback(interaction):
        if interaction.user.id != uid:
            return await interaction.response.send_message(
                "This setup belongs to someone else.", ephemeral=True)
        if uid not in WIZ:
            return await interaction.response.send_message(
                "This setup has ended. Run `credits setup` again.", ephemeral=True)
        await fn(interaction, uid)
    return callback


async def advance(interaction, uid):
    st = WIZ[uid]
    st["step"] += 1
    if st["step"] >= len(STEPS):
        return await finish(interaction, uid)
    await show(interaction, wiz_view(uid, interaction.guild))


def pick_handler(key, convert):
    """Returns the handler for a dropdown or picker. The picked value is read from the interaction."""
    async def handler(interaction, uid):
        raw = interaction.data["values"][0]
        WIZ[uid]["answers"][key] = convert(raw)
        await advance(interaction, uid)
    return handler


def make_log_handler():
    async def handler(interaction, uid):
        await interaction.response.defer()
        guild = interaction.guild
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True),
        }
        try:
            channel = await guild.create_text_channel("chat-rewards-logs", overwrites=overwrites,
                                                      reason="Chat Rewards setup")
        except discord.HTTPException:
            return await interaction.followup.send(
                "I couldn't create a log channel. Give me Manage Channels and try again.", ephemeral=True)
        WIZ[uid]["answers"]["log"] = channel.id
        await advance(interaction, uid)
    return handler


def build_control(uid, step):
    """The dropdown or picker for this step, as a list of layout rows."""
    key, kind = step["key"], step["kind"]
    rows = []
    if kind in ("channel", "role"):
        if kind == "channel":
            picker = discord.ui.ChannelSelect(placeholder=step["placeholder"],
                                              channel_types=[discord.ChannelType.text])
            picker.callback = owned(uid, pick_handler(key, lambda v: int(v)))
        else:
            picker = discord.ui.RoleSelect(placeholder=step["placeholder"], max_values=1)
            picker.callback = owned(uid, pick_handler(key, lambda v: int(v)))
        rows.append(discord.ui.ActionRow(picker))
        if step.get("make"):
            make = discord.ui.Button(label="Make One for Me", style=discord.ButtonStyle.secondary)
            make.callback = owned(uid, make_log_handler())
            rows.append(discord.ui.ActionRow(make))
    elif kind == "rate":
        picker = discord.ui.Select(placeholder=step["placeholder"],
                                   options=[discord.SelectOption(label=name, value=name) for name in RATES])
        picker.callback = owned(uid, pick_handler(key, lambda v: v))
        rows.append(discord.ui.ActionRow(picker))
    elif kind == "delete":
        picker = discord.ui.Select(
            placeholder=step["placeholder"],
            options=[discord.SelectOption(label=label, value=str(value), description=desc[:100])
                     for label, desc, value in DELETE_OPTIONS])
        picker.callback = owned(uid, pick_handler(key, lambda v: int(v)))
        rows.append(discord.ui.ActionRow(picker))
    return rows


async def go_back(interaction, uid):
    WIZ[uid]["step"] = max(0, WIZ[uid]["step"] - 1)
    await show(interaction, wiz_view(uid, interaction.guild))


async def skip_step(interaction, uid):
    await advance(interaction, uid)


async def cancel_setup(interaction, uid):
    WIZ.pop(uid, None)
    await show(interaction, card("Quick Setup cancelled", ["Nothing was changed."]))


def nav_row(uid):
    back = discord.ui.Button(label="Go Back", style=discord.ButtonStyle.primary)
    cancel = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.danger)
    skip = discord.ui.Button(label="Skip", style=discord.ButtonStyle.primary)
    back.callback = owned(uid, go_back)
    cancel.callback = owned(uid, cancel_setup)
    skip.callback = owned(uid, skip_step)
    return discord.ui.ActionRow(back, cancel, skip)


def wiz_view(uid, guild):
    st = WIZ[uid]
    step = STEPS[st["step"]]
    body = [
        discord.ui.TextDisplay(f"### Quick Setup - {step['title']}"),
        discord.ui.TextDisplay(f"▶️ **{step['question']}**\n\n{step['body']}"),
    ]
    body += build_control(uid, step)
    body.append(nav_row(uid))
    layout = discord.ui.LayoutView(timeout=900)
    layout.add_item(discord.ui.Container(*body, accent_colour=discord.Colour(GOLD)))
    return layout


async def finish(interaction, uid):
    st = WIZ.pop(uid)
    a = st["answers"]
    data = db()
    c = cr_cfg(data)
    # Anything the person skipped keeps its current value.
    if "active" in a:
        c["active"] = a["active"]
    if "rate" in a:
        c["rate"] = a["rate"]
        c["reward"] = RATES[a["rate"]]
    if "autodelete" in a:
        c["autodelete"] = a["autodelete"]
    if "mod" in a:
        c["mod_role"] = a["mod"]
    if "log" in a:
        c["log"] = a["log"]
    if "boost" in a:
        c["boost"] = a["boost"]
    c["setup_done"] = True
    save(data)
    lines = [
        f"**Active channel:** {mention_channel(c.get('active'))}",
        f"**Reward rate:** {c.get('rate', 'Medium')} ({c['reward'][0]}-{c['reward'][1]} every {MILESTONE} messages)",
        f"**Auto-delete:** {delete_label(c.get('autodelete', 0))}",
        f"**Mod role:** {mention_role(c.get('mod_role'))}",
        f"**Logs:** {mention_channel(c.get('log'))}",
        f"**Boost rewards:** {mention_channel(c.get('boost'))}",
    ]
    await show(interaction, card("Chat Rewards is set up", lines))
    await log_change(interaction.guild, f"{interaction.user.mention} finished the Chat Rewards setup.")


@M.credits_group.command(name="setup")
@commands.has_permissions(manage_guild=True)
async def credits_setup(ctx):
    """Opens the Chat Rewards quick setup."""
    WIZ[ctx.author.id] = {"step": 0, "answers": {}}
    await ctx.send(view=wiz_view(ctx.author.id, ctx.guild))


# ---------- daily ----------

@bot.hybrid_group(name="daily", invoke_without_command=True)
async def daily_group(ctx):
    """Claims your daily credits once per UTC day."""
    data = db()
    c = cr_cfg(data)
    key = str(ctx.author.id)
    now = datetime.now(timezone.utc)
    today = now.date().isoformat()
    if c["last_daily"].get(key) == today:
        tomorrow = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)
        return await ctx.send(view=card("Daily",
                                        [f"You already claimed today. Next claim <t:{int(tomorrow.timestamp())}:R>."]))
    c["last_daily"][key] = today
    cr_add(c, ctx.author.id, c["daily"])
    _bump(data, ctx.author.id, "claims")
    save(data)
    await ctx.send(view=card("Daily claimed",
                             [f"You got {cr_fmt(c, c['daily'])}.",
                              f"You now have {cr_fmt(c, cr_balance(c, ctx.author.id))}."]))


@daily_group.command(name="limit")
@commands.has_permissions(manage_guild=True)
async def daily_limit(ctx, amount: commands.Range[int, 0, 1_000_000_000]):
    """Sets how many credits the daily claim gives."""
    data = db()
    c = cr_cfg(data)
    c["daily"] = amount
    save(data)
    await ctx.send(view=card("Daily credits", [f"Daily claim is now {cr_fmt(c, amount)}."]))


# ---------- shop ----------

def shop_data(data):
    sh = data.setdefault("shop", {})
    sh.setdefault("items", [])
    sh.setdefault("next", 1)
    return sh


def find_item(item_id):
    return next((x for x in shop_data(db())["items"] if x["id"] == item_id), None)


def parse_stock(text):
    """'infinite' gives None (unlimited). A number gives that number. Anything else gives -1."""
    t = text.strip().lower()
    if t in ("infinite", "unlimited"):
        return None
    try:
        value = int(t)
    except ValueError:
        return -1
    return value if value >= 0 else -1


def item_text(c, it):
    stock = "Unlimited" if it["stock"] is None else f"{it['stock']} left"
    title = f"{(it['emoji'] + ' ') if it.get('emoji') else ''}**{it['name']}**"
    if it.get("category"):
        title += f" · {it['category']}"
    detail = f"{cr_fmt(c, it['price'])} · {stock}"
    if it.get("role"):
        detail += f" · gives <@&{it['role']}>"
    lines = [title, detail]
    if it.get("description"):
        lines.append(it["description"])
    return "\n".join(lines)


async def buy_cb(interaction):
    data = db()
    c = cr_cfg(data)
    sh = shop_data(data)
    item_id = int(interaction.data["values"][0])
    it = next((x for x in sh["items"] if x["id"] == item_id), None)
    if it is None:
        return await interaction.response.send_message("That item is gone.", ephemeral=True)
    if it["stock"] == 0:
        return await interaction.response.send_message(f"**{it['name']}** is sold out.", ephemeral=True)
    balance = cr_balance(c, interaction.user.id)
    if balance < it["price"]:
        return await interaction.response.send_message(
            f"**{it['name']}** costs {cr_fmt(c, it['price'])}. You have {cr_fmt(c, balance)}.", ephemeral=True)
    cr_add(c, interaction.user.id, -it["price"])
    if it["stock"] is not None:
        it["stock"] -= 1
    save(data)
    role = interaction.guild.get_role(it["role"]) if it.get("role") else None
    if role:
        try:
            await interaction.user.add_roles(role, reason="Shop purchase")
        except discord.HTTPException:
            pass
    await interaction.response.send_message(
        view=card("Purchased", [f"You bought **{it['name']}** for {cr_fmt(c, it['price'])}.",
                                f"Balance: {cr_fmt(c, cr_balance(c, interaction.user.id))}"]),
        ephemeral=True)


def shop_view(guild):
    data = db()
    c = cr_cfg(data)
    items = shop_data(data)["items"]
    body = [discord.ui.TextDisplay(f"## {sb(guild, 'sb_bag', '🛍️')} Shop")]
    if not items:
        body.append(discord.ui.TextDisplay("The shop is empty right now."))
    for it in items:
        body.append(discord.ui.Separator())
        body.append(discord.ui.TextDisplay(item_text(c, it)))
    if items:
        options = [discord.SelectOption(label=it["name"][:100], value=str(it["id"]),
                                        description=f"{it['price']:,} {c['name']}"[:100],
                                        emoji=parse_emoji(it.get("emoji")))
                   for it in items[:25]]
        picker = discord.ui.Select(placeholder="Pick an item to buy", options=options)
        picker.callback = buy_cb
        body.append(discord.ui.Separator())
        body.append(discord.ui.ActionRow(picker))
    return _gold_box(GOLD, body)


class ShopAddModal(discord.ui.Modal, title="Add Shop Item"):
    def __init__(self):
        super().__init__()
        self.role_pick = discord.ui.RoleSelect(placeholder="Select a role to add to shop", max_values=1)
        self.add_item(discord.ui.Label(
            text="Role & Basic Info",
            description="This is what your members can purchase",
            component=self.role_pick))
        self.cost = discord.ui.TextInput(label="Cost", placeholder="Enter the cost in credits", max_length=9)
        self.stock = discord.ui.TextInput(label="Stock", placeholder="Type 'infinite' or a number", max_length=6)
        self.add_item(self.cost)
        self.add_item(self.stock)

    async def on_submit(self, interaction: discord.Interaction):
        if not self.role_pick.values:
            return await interaction.response.send_message("Pick a role to add to the shop.", ephemeral=True)
        role = self.role_pick.values[0]
        try:
            price = int(self.cost.value.strip())
        except ValueError:
            price = -1
        if price < 0:
            return await interaction.response.send_message(
                "The cost must be a whole number, 0 or more.", ephemeral=True)
        stock = parse_stock(self.stock.value)
        if stock == -1:
            return await interaction.response.send_message(
                "Stock must be 'infinite' or a whole number, 0 or more.", ephemeral=True)
        data = db()
        sh = shop_data(data)
        item = {"id": sh["next"], "name": role.name[:60], "role": role.id, "price": price,
                "stock": stock, "category": None, "description": None, "emoji": None}
        sh["next"] += 1
        sh["items"].append(item)
        save(data)
        note = (f"Added **{item['name']}**. Want to add a category, description or emoji? "
                "Press **Edit an item**.")
        await interaction.response.send_message(view=shop_manage_view(interaction.guild, note), ephemeral=True)


class ShopEditModal(discord.ui.Modal, title="Edit Shop Item"):
    def __init__(self, item):
        super().__init__()
        self.item_id = item["id"]
        self.category = discord.ui.TextInput(label="Category (optional)", required=False, max_length=40,
                                             default=item.get("category") or None)
        self.description = discord.ui.TextInput(label="Description (optional)", required=False, max_length=200,
                                                style=discord.TextStyle.paragraph,
                                                default=item.get("description") or None)
        self.emoji = discord.ui.TextInput(label="Emoji (optional)", required=False, max_length=64,
                                          default=item.get("emoji") or None)
        self.cost = discord.ui.TextInput(label="Cost", max_length=9, default=str(item["price"]))
        self.stock = discord.ui.TextInput(label="Stock", max_length=6,
                                          default="infinite" if item["stock"] is None else str(item["stock"]))
        for box in (self.category, self.description, self.emoji, self.cost, self.stock):
            self.add_item(box)

    async def on_submit(self, interaction: discord.Interaction):
        item = find_item(self.item_id)
        if item is None:
            return await interaction.response.send_message("That item no longer exists.", ephemeral=True)
        try:
            price = int(self.cost.value.strip())
        except ValueError:
            price = -1
        if price < 0:
            return await interaction.response.send_message(
                "The cost must be a whole number, 0 or more.", ephemeral=True)
        stock = parse_stock(self.stock.value)
        if stock == -1:
            return await interaction.response.send_message(
                "Stock must be 'infinite' or a whole number, 0 or more.", ephemeral=True)
        item["category"] = self.category.value.strip() or None
        item["description"] = self.description.value.strip() or None
        item["emoji"] = self.emoji.value.strip() or None
        item["price"] = price
        item["stock"] = stock
        data = db()
        sh = shop_data(data)
        sh["items"] = [item if x["id"] == item["id"] else x for x in sh["items"]]
        save(data)
        await interaction.response.send_message(
            view=shop_manage_view(interaction.guild, f"Updated **{item['name']}**."), ephemeral=True)


async def open_add(interaction):
    if not is_staff(interaction.user):
        return await deny(interaction)
    await interaction.response.send_modal(ShopAddModal())


async def open_pick_edit(interaction):
    if not is_staff(interaction.user):
        return await deny(interaction)
    items = shop_data(db())["items"]
    if not items:
        return await interaction.response.send_message("There are no items to edit yet.", ephemeral=True)

    async def chosen(i2):
        if not is_staff(i2.user):
            return await deny(i2)
        item = find_item(int(i2.data["values"][0]))
        if item is None:
            return await i2.response.send_message("That item is gone.", ephemeral=True)
        await i2.response.send_modal(ShopEditModal(item))

    await interaction.response.send_message(view=pick_item_view("Edit which item?", items, chosen),
                                            ephemeral=True)


async def open_pick_remove(interaction):
    if not is_staff(interaction.user):
        return await deny(interaction)
    items = shop_data(db())["items"]
    if not items:
        return await interaction.response.send_message("There are no items to remove.", ephemeral=True)

    async def chosen(i2):
        if not is_staff(i2.user):
            return await deny(i2)
        data = db()
        sh = shop_data(data)
        item = next((x for x in sh["items"] if x["id"] == int(i2.data["values"][0])), None)
        if item is None:
            return await i2.response.send_message("That item is gone.", ephemeral=True)
        sh["items"].remove(item)
        save(data)
        await i2.response.edit_message(view=card("Removed", [f"**{item['name']}** was removed from the shop."]))

    await interaction.response.send_message(view=pick_item_view("Remove which item?", items, chosen),
                                            ephemeral=True)


def pick_item_view(title, items, on_pick):
    picker = discord.ui.Select(placeholder="Pick an item",
                               options=[discord.SelectOption(label=it["name"][:100], value=str(it["id"]))
                                        for it in items[:25]])
    picker.callback = on_pick
    return _gold_box(GOLD, [discord.ui.TextDisplay(f"## {title}"), discord.ui.ActionRow(picker)])


def shop_manage_view(guild, note=None):
    data = db()
    c = cr_cfg(data)
    items = shop_data(data)["items"]
    body = [discord.ui.TextDisplay(f"## {sb(guild, 'sb_crown', '👑')} Shop manager")]
    if note:
        body.append(discord.ui.TextDisplay(note))
    if not items:
        body.append(discord.ui.TextDisplay("No items yet. Press **Add an item** to make the first one."))
    for it in items:
        body.append(discord.ui.Separator())
        body.append(discord.ui.TextDisplay(item_text(c, it)))
    body.append(discord.ui.Separator())
    add = discord.ui.Button(label="Add an item", style=discord.ButtonStyle.success)
    edit = discord.ui.Button(label="Edit an item", style=discord.ButtonStyle.primary, disabled=not items)
    remove = discord.ui.Button(label="Remove an item", style=discord.ButtonStyle.danger, disabled=not items)
    add.callback = open_add
    edit.callback = open_pick_edit
    remove.callback = open_pick_remove
    body.append(discord.ui.ActionRow(add, edit, remove))
    return _gold_box(GOLD, body)


@bot.hybrid_group(name="shop", invoke_without_command=True)
async def shop_group(ctx):
    """Shows the shop. Pick an item in the dropdown to buy it."""
    await ctx.send(view=shop_view(ctx.guild))


@shop_group.command(name="manage")
@commands.has_permissions(manage_guild=True)
async def shop_manage_cmd(ctx):
    """Opens the shop manager with Add, Edit and Remove buttons."""
    await ctx.send(view=shop_manage_view(ctx.guild))


# ---------- quests ----------

DAILY_POOL = [
    {"id": "quiz1", "text": "Answer a quiz correctly", "stat": "quiz_wins", "target": 1, "reward": 8},
    {"id": "msgs5", "text": "Chat 5 messages", "stat": "msgs", "target": 5, "reward": 5},
    {"id": "msgs25", "text": "Chat 25 messages", "stat": "msgs", "target": 25, "reward": 15},
    {"id": "react5", "text": "React to 5 messages", "stat": "reacts", "target": 5, "reward": 8},
    {"id": "claim1", "text": "Claim your daily credits", "stat": "claims", "target": 1, "reward": 5},
    {"id": "play3", "text": "Play 3 games", "stat": "games", "target": 3, "reward": 10},
    {"id": "win1", "text": "Win 1 game", "stat": "wins", "target": 1, "reward": 12},
    {"id": "ttt2", "text": "Play 2 Tic-Tac-Toe games", "stat": "ttt_games", "target": 2, "reward": 8},
    {"id": "rps3", "text": "Play 3 Rock Paper Scissors games", "stat": "rps_games", "target": 3, "reward": 8},
    {"id": "cf3", "text": "Play 3 Conflip games", "stat": "cf_games", "target": 3, "reward": 8},
]
WEEKLY_POOL = [
    {"id": "quiz3", "text": "Answer 3 quizzes correctly", "stat": "quiz_wins", "target": 3, "reward": 40},
    {"id": "msgs150", "text": "Chat 150 messages", "stat": "msgs", "target": 150, "reward": 50},
    {"id": "react30", "text": "React to 30 messages", "stat": "reacts", "target": 30, "reward": 30},
    {"id": "win5", "text": "Win 5 games", "stat": "wins", "target": 5, "reward": 60},
    {"id": "play10", "text": "Play 10 games", "stat": "games", "target": 10, "reward": 40},
    {"id": "vouch2", "text": "Give 2 vouches", "stat": "vouches", "target": 2, "reward": 50},
    {"id": "claim5", "text": "Claim your daily credits 5 times", "stat": "claims", "target": 5, "reward": 40},
    {"id": "ttt_win3", "text": "Win 3 Tic-Tac-Toe games", "stat": "ttt_wins", "target": 3, "reward": 45},
    {"id": "rps_win3", "text": "Win 3 Rock Paper Scissors games", "stat": "rps_wins", "target": 3, "reward": 45},
    {"id": "cf_win3", "text": "Win 3 Conflip games", "stat": "cf_wins", "target": 3, "reward": 45},
]


def quest_periods():
    """Start, end and a unique id for the current daily and weekly periods (UTC)."""
    today = datetime.now(timezone.utc).date()
    day_start = datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc)
    week_start = day_start - timedelta(days=today.weekday())
    return {
        "daily": (day_start, day_start + timedelta(days=1), f"daily:{today.isoformat()}"),
        "weekly": (week_start, week_start + timedelta(days=7), f"weekly:{week_start.date().isoformat()}"),
    }


def current_quests(kind, periods):
    """Three quests picked from the pool. Everyone gets the same set until the timer runs out."""
    pool = DAILY_POOL if kind == "daily" else WEEKLY_POOL
    return random.Random(periods[kind][2]).sample(pool, 3)


def _bump(data, uid, stat, n=1):
    """Adds to this member's counters for the current daily and weekly periods. Does not save."""
    key = str(uid)
    store = data.setdefault("quest_stats", {})
    periods = quest_periods()
    for kind in ("daily", "weekly"):
        pid = periods[kind][2]
        bucket = store.setdefault(pid, {}).setdefault(key, {})
        bucket[stat] = bucket.get(stat, 0) + n
    cutoff = (datetime.now(timezone.utc).date() - timedelta(days=40)).isoformat()
    for pid in [p for p in store if p.split(":", 1)[1] < cutoff]:
        del store[pid]


def bump(uid, stat, n=1):
    data = db()
    _bump(data, uid, stat, n)
    save(data)


def quest_progress(data, uid, q, kind, periods):
    if q["stat"] == "vouches":
        since = periods[kind][0].timestamp()
        return sum(1 for v in data["vouches"] if v["giver"] == uid and v["time"] >= since)
    pid = periods[kind][2]
    return data.get("quest_stats", {}).get(pid, {}).get(str(uid), {}).get(q["stat"], 0)


def quest_claim_button(uid, kind, q, pid):
    btn = discord.ui.Button(label=f"Claim {q['reward']} credits", style=discord.ButtonStyle.success)

    async def claim(interaction):
        if interaction.user.id != uid:
            return await interaction.response.send_message("These quests belong to someone else.", ephemeral=True)
        data = db()
        c = cr_cfg(data)
        periods = quest_periods()
        if periods[kind][2] != pid:
            return await interaction.response.send_message("That quest has changed. Run `quests` again.", ephemeral=True)
        claims = c.setdefault("quest_claims", {})
        key = f"{uid}:{pid}:{q['id']}"
        if claims.get(key):
            return await interaction.response.send_message("You already claimed this one.", ephemeral=True)
        if quest_progress(data, uid, q, kind, periods) < q["target"]:
            return await interaction.response.send_message("You haven't finished this quest yet.", ephemeral=True)
        claims[key] = True
        cr_add(c, uid, q["reward"])
        save(data)
        await interaction.response.edit_message(view=quests_view(interaction.guild, interaction.user))

    btn.callback = claim
    return btn


def quests_view(guild, member):
    data = db()
    c = cr_cfg(data)
    periods = quest_periods()
    claims = c.setdefault("quest_claims", {})
    body = [discord.ui.TextDisplay(f"## {sb(guild, 'sb_crown', '👑')} Quests"),
            discord.ui.TextDisplay("Quests change when their timer runs out. Finish one and press its button to claim it.")]
    buttons = []
    for kind, title in (("daily", "Daily quests"), ("weekly", "Weekly quests")):
        end = periods[kind][1]
        pid = periods[kind][2]
        body.append(discord.ui.Separator())
        body.append(discord.ui.TextDisplay(f"**{title}** · changes <t:{int(end.timestamp())}:R>"))
        for q in current_quests(kind, periods):
            prog = min(quest_progress(data, member.id, q, kind, periods), q["target"])
            done = claims.get(f"{member.id}:{pid}:{q['id']}")
            if done:
                status = "✅ Claimed"
            elif prog >= q["target"]:
                status = "🎁 Ready to claim"
                buttons.append(quest_claim_button(member.id, kind, q, pid))
            else:
                status = f"{prog}/{q['target']}"
            body.append(discord.ui.TextDisplay(f"{q['text']}\n{status} · reward {cr_fmt(c, q['reward'])}"))
    body.append(discord.ui.Separator())
    body.append(discord.ui.TextDisplay("-# Game winnings only pay out when you wager. Quest rewards always pay out."))
    for i in range(0, len(buttons), 5):
        body.append(discord.ui.ActionRow(*buttons[i:i + 5]))
    return _gold_box(GOLD, body)


@bot.hybrid_command(name="quests")
async def quests_cmd(ctx):
    """Shows your daily and weekly quests, with a timer for when they change."""
    await ctx.send(view=quests_view(ctx.guild, ctx.author))


# ---------- quest counters ----------

@bot.listen("on_message")
async def quest_message_counter(message):
    if message.author.bot or message.guild is None:
        return
    if message.content.startswith(M.guild_prefix(message.guild)):
        return
    bump(message.author.id, "msgs")


@bot.listen("on_raw_reaction_add")
async def quest_reaction_counter(payload):
    if payload.guild_id is None or payload.member is None or payload.member.bot:
        return
    bump(payload.user_id, "reacts")


# ---------- games: Tic-Tac-Toe, Rock Paper Scissors, Conflip ----------

_drop_top("tictactoe")

GAME_LABELS = {"ttt": "Tic-Tac-Toe", "rps": "Rock Paper Scissors", "cf": "Conflip"}
MATCHES = {}  # challenge message id -> match
TTT_WIN_LINES = [(0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6)]
RPS_BEATS = {"rock": "scissors", "paper": "rock", "scissors": "paper"}
RPS_ICONS = {"rock": "🪨", "paper": "📄", "scissors": "✂️"}


def _cur_name():
    return cr_cfg(db())["name"]


def _balance(uid):
    return cr_balance(cr_cfg(db()), uid)


def _credit(uid, amount):
    data = db()
    cr_add(cr_cfg(data), uid, amount)
    save(data)


def _wager_line(w):
    if w:
        return f"Wager: **{w}** {_cur_name()} each."
    return "No wager. Nobody wins or loses credits."


def _record_result(data, players, game, winner):
    for uid in players:
        _bump(data, uid, "games")
        _bump(data, uid, f"{game}_games")
    if winner is not None:
        _bump(data, winner, "wins")
        _bump(data, winner, f"{game}_wins")


def settle(m, winner):
    """Pays out a 1v1 match. Both players' wagers were already taken when the match started."""
    data = db()
    c = cr_cfg(data)
    w = m["wager"]
    players = [m["a"], m["b"]]
    if w:
        if winner is None:
            for uid in players:
                cr_add(c, uid, w)
        else:
            cr_add(c, winner, 2 * w)
    _record_result(data, players, m["game"], winner)
    save(data)
    MATCHES.pop(m["msg"], None)


def payout_line(m, winner):
    if not m["wager"]:
        return ""
    if winner is None:
        return f"\nBoth players got their {m['wager']} {_cur_name()} back."
    return f"\n<@{winner}> won **{2 * m['wager']}** {_cur_name()}."


def _challenge_text(m):
    target = f"<@{m['target']}>" if m["target"] else "anyone"
    return (f"**{GAME_LABELS[m['game']]}** · <@{m['a']}> challenged {target}.\n"
            f"{_wager_line(m['wager'])}\n"
            "Press **Accept** to play. The challenge expires in 3 minutes.")


def ttt_text(m):
    turn_uid = m["a"] if m["turn"] == "X" else m["b"]
    mark = "❌" if m["turn"] == "X" else "⭕"
    return (f"**Tic-Tac-Toe** · ❌ <@{m['a']}> vs ⭕ <@{m['b']}>\n{_wager_line(m['wager'])}\n"
            f"Turn: {mark} <@{turn_uid}>")


def rps_text(m):
    lines = [f"**Rock Paper Scissors** · <@{m['a']}> vs <@{m['b']}>", _wager_line(m["wager"])]
    if m["state"] == "playing":
        lines.append("Pick below. Picks stay hidden until both players lock in.")
    if m.get("note"):
        lines.append(m["note"])
    return "\n".join(lines)


class TTTView(discord.ui.View):
    def __init__(self, match):
        super().__init__(timeout=600)
        self.m = match
        for idx in range(9):
            mark = match["board"][idx]
            style = (discord.ButtonStyle.danger if mark == "X"
                     else discord.ButtonStyle.primary if mark == "O"
                     else discord.ButtonStyle.secondary)
            btn = discord.ui.Button(label=mark or "·", style=style, row=idx // 3,
                                    disabled=bool(mark) or match["state"] != "playing")
            btn.callback = self._make(idx)
            self.add_item(btn)

    def _make(self, idx):
        async def cb(interaction):
            await self.play(interaction, idx)
        return cb

    async def play(self, interaction, idx):
        m = self.m
        uid = interaction.user.id
        if m["state"] != "playing":
            return await interaction.response.send_message("This game is over.", ephemeral=True)
        mark = "X" if uid == m["a"] else "O" if uid == m["b"] else None
        if mark is None:
            return await interaction.response.send_message("You're not in this game.", ephemeral=True)
        if mark != m["turn"]:
            return await interaction.response.send_message("It's not your turn.", ephemeral=True)
        if m["board"][idx]:
            return await interaction.response.defer()
        m["board"][idx] = mark
        if any(all(m["board"][i] == mark for i in line) for line in TTT_WIN_LINES):
            m["state"] = "done"
            settle(m, uid)
            text = f"🏆 <@{uid}> wins!{payout_line(m, uid)}"
            return await interaction.response.edit_message(content=text, view=TTTView(m))
        if all(m["board"]):
            m["state"] = "done"
            settle(m, None)
            return await interaction.response.edit_message(
                content=f"It's a draw.{payout_line(m, None)}", view=TTTView(m))
        m["turn"] = "O" if mark == "X" else "X"
        await interaction.response.edit_message(content=ttt_text(m), view=TTTView(m))


class RPSView(discord.ui.View):
    def __init__(self, match):
        super().__init__(timeout=600)
        self.m = match
        for choice in RPS_BEATS:
            btn = discord.ui.Button(label=f"{RPS_ICONS[choice]} {choice.title()}",
                                    style=discord.ButtonStyle.primary,
                                    disabled=match["state"] != "playing")
            btn.callback = self._make(choice)
            self.add_item(btn)

    def _make(self, choice):
        async def cb(interaction):
            await self.pick(interaction, choice)
        return cb

    async def pick(self, interaction, choice):
        m = self.m
        uid = interaction.user.id
        if m["state"] != "playing":
            return await interaction.response.send_message("This game is over.", ephemeral=True)
        if uid not in (m["a"], m["b"]):
            return await interaction.response.send_message("You're not in this game.", ephemeral=True)
        if uid in m["picks"]:
            return await interaction.response.send_message(
                "You already locked in. Waiting for the other player.", ephemeral=True)
        m["picks"][uid] = choice
        if len(m["picks"]) < 2:
            return await interaction.response.send_message(
                f"Locked in {RPS_ICONS[choice]}. Waiting for the other player.", ephemeral=True)
        a_pick, b_pick = m["picks"][m["a"]], m["picks"][m["b"]]
        reveal = f"<@{m['a']}> {RPS_ICONS[a_pick]} vs <@{m['b']}> {RPS_ICONS[b_pick]}"
        if a_pick == b_pick:
            m["picks"] = {}
            m["note"] = f"{reveal}\nBoth picked the same. Pick again."
            return await interaction.response.edit_message(content=rps_text(m), view=RPSView(m))
        winner = m["a"] if RPS_BEATS[a_pick] == b_pick else m["b"]
        m["state"] = "done"
        settle(m, winner)
        text = f"{rps_text(m)}\n{reveal}\n🏆 <@{winner}> wins!{payout_line(m, winner)}"
        await interaction.response.edit_message(content=text, view=RPSView(m))


class ChallengeView(discord.ui.View):
    def __init__(self, match):
        super().__init__(timeout=200)
        self.m = match
        accept = discord.ui.Button(label="Accept", style=discord.ButtonStyle.success)
        decline = discord.ui.Button(label="Decline / Cancel", style=discord.ButtonStyle.danger)
        accept.callback = self.on_accept
        decline.callback = self.on_decline
        self.add_item(accept)
        self.add_item(decline)

    async def on_accept(self, interaction):
        m = self.m
        uid = interaction.user.id
        if m["state"] != "open":
            return await interaction.response.send_message("This challenge is over.", ephemeral=True)
        if uid == m["a"]:
            return await interaction.response.send_message("You can't accept your own challenge.", ephemeral=True)
        if m["target"] and uid != m["target"]:
            return await interaction.response.send_message("This challenge is for someone else.", ephemeral=True)
        if m["wager"] and _balance(uid) < m["wager"]:
            return await interaction.response.send_message(
                f"You need {m['wager']} {_cur_name()} to accept this wager.", ephemeral=True)
        if m["wager"]:
            _credit(uid, -m["wager"])
        m["b"] = uid
        m["state"] = "playing"
        if m["game"] == "ttt":
            m["board"] = [None] * 9
            m["turn"] = "X"
            content, view = ttt_text(m), TTTView(m)
        else:
            m["picks"] = {}
            content, view = rps_text(m), RPSView(m)
        await interaction.response.edit_message(content=content, view=view)

    async def on_decline(self, interaction):
        m = self.m
        uid = interaction.user.id
        if m["state"] != "open":
            return await interaction.response.send_message("This challenge is over.", ephemeral=True)
        if uid == m["a"]:
            reason = "Challenge cancelled."
        elif m["target"] and uid == m["target"]:
            reason = "Challenge declined."
        else:
            return await interaction.response.send_message(
                "Only the challenger or the challenged player can do that.", ephemeral=True)
        m["state"] = "cancelled"
        refund = f" {m['wager']} {_cur_name()} refunded." if m["wager"] else ""
        if m["wager"]:
            _credit(m["a"], m["wager"])
        MATCHES.pop(m["msg"], None)
        await interaction.response.edit_message(content=f"{reason}{refund}", view=None)


async def expire_challenge(msg, m):
    await asyncio.sleep(180)
    if m["state"] != "open":
        return
    m["state"] = "cancelled"
    if m["wager"]:
        _credit(m["a"], m["wager"])
    MATCHES.pop(m["msg"], None)
    try:
        await msg.edit(content="Challenge expired. Any wager was refunded.", view=None)
    except discord.HTTPException:
        pass


async def start_challenge(ctx, game, opponent, wager):
    if wager < 0:
        return await ctx.send("The wager can't be negative.")
    if opponent and (opponent.bot or opponent.id == ctx.author.id):
        return await ctx.send("Pick someone other than yourself or a bot.")
    if wager and _balance(ctx.author.id) < wager:
        return await ctx.send(f"You only have {_balance(ctx.author.id)} {_cur_name()}.")
    if wager:
        _credit(ctx.author.id, -wager)
    m = {"game": game, "a": ctx.author.id, "b": None, "target": opponent.id if opponent else None,
         "wager": wager, "state": "open", "msg": None}
    msg = await ctx.send(content=_challenge_text(m), view=ChallengeView(m))
    m["msg"] = msg.id
    MATCHES[msg.id] = m
    asyncio.create_task(expire_challenge(msg, m))


class ConflipView(discord.ui.View):
    def __init__(self, uid, wager):
        super().__init__(timeout=120)
        self.uid = uid
        self.wager = wager
        self.done = False
        for side in ("heads", "tails"):
            btn = discord.ui.Button(label=side.title(), style=discord.ButtonStyle.primary)
            btn.callback = self._make(side)
            self.add_item(btn)

    def _make(self, side):
        async def cb(interaction):
            await self.call(interaction, side)
        return cb

    async def call(self, interaction, side):
        if interaction.user.id != self.uid:
            return await interaction.response.send_message("This coin flip belongs to someone else.", ephemeral=True)
        if self.done:
            return await interaction.response.send_message("Already flipped.", ephemeral=True)
        self.done = True
        flip = random.choice(["heads", "tails"])
        won = flip == side
        data = db()
        c = cr_cfg(data)
        if self.wager and won:
            cr_add(c, self.uid, 2 * self.wager)
        _record_result(data, [self.uid], "cf", self.uid if won else None)
        save(data)
        lines = [f"🪙 It landed on **{flip}**. You called {side}.",
                 "**You win!**" if won else "**You lose.**"]
        if self.wager:
            lines.append(f"Paid out {2 * self.wager} {_cur_name()}." if won
                         else f"You lost {self.wager} {_cur_name()}.")
        await interaction.response.edit_message(content="\n".join(lines), view=None)

    async def on_timeout(self):
        if not self.done and self.wager:
            _credit(self.uid, self.wager)


@bot.hybrid_command(name="tictactoe")
async def tictactoe_cmd(ctx, opponent: discord.Member = None, wager: int = 0):
    """Challenges someone to Tic-Tac-Toe. Add a wager in credits, or leave it out to play for fun."""
    await start_challenge(ctx, "ttt", opponent, wager)


@bot.hybrid_command(name="rockpaperscissors", aliases=["rps"])
async def rps_cmd(ctx, opponent: discord.Member = None, wager: int = 0):
    """Challenges someone to Rock Paper Scissors. Add a wager in credits, or leave it out to play for fun."""
    await start_challenge(ctx, "rps", opponent, wager)


@bot.hybrid_command(name="conflip")
async def conflip_cmd(ctx, wager: int = 0):
    """Call heads or tails. Add a wager in credits, or leave it out to play for fun."""
    if wager < 0:
        return await ctx.send("The wager can't be negative.")
    if wager and _balance(ctx.author.id) < wager:
        return await ctx.send(f"You only have {_balance(ctx.author.id)} {_cur_name()}.")
    if wager:
        _credit(ctx.author.id, -wager)
    text = f"🪙 **Conflip** · Call it.\n{_wager_line(wager)}"
    await ctx.send(content=text, view=ConflipView(ctx.author.id, wager))


# ---------- quizzes ----------

QUIZ_REWARD = 10          # credits for the first correct answer
QUIZ_SECONDS = 300        # how long a quiz stays open
LETTERS = "abcd"
QUIZZES = {}              # channel id -> running quiz

QUIZ_DEFAULTS = [
    {"q": "What is the capital of France?", "opts": ["Berlin", "Madrid", "Paris", "Rome"], "answer": "c"},
    {"q": "How many legs does a spider have?", "opts": ["6", "8", "10", "12"], "answer": "b"},
    {"q": "Which planet is closest to the Sun?", "opts": ["Venus", "Mercury", "Mars", "Earth"], "answer": "b"},
    {"q": "What is 7 × 6?", "opts": ["36", "42", "48", "54"], "answer": "b"},
]


def quiz_bank(data):
    bank = data.setdefault("quiz_bank", [])
    if not bank:
        bank.extend({"q": x["q"], "opts": list(x["opts"]), "answer": x["answer"]} for x in QUIZ_DEFAULTS)
    return bank


def quiz_options(s, reveal=False):
    lines = []
    for i, opt in enumerate(s["opts"]):
        mark = " ✅" if reveal and i == s["answer"] else ""
        lines.append(f"{LETTERS[i]}) {opt}{mark}")
    return "\n".join(lines)


def quiz_text(s):
    return (f"🧠 **Quiz** · {s['q']}\n{quiz_options(s)}\n"
            "Press **1, 2, 3 or 4** to answer. One try each. "
            "Answers stay hidden until someone gets it right.")


def quiz_reveal(s):
    lines = [f"🧠 **Quiz** · {s['q']}", quiz_options(s, reveal=True)]
    if s["winner"] is not None:
        lines.append(f"\n🏆 <@{s['winner']}> got it right and earned **{QUIZ_REWARD}** {_cur_name()}.")
    lines.append("**Everyone's answers:**")
    for uid, i in s["attempts"].items():
        mark = "✅" if i == s["answer"] else "❌"
        lines.append(f"{mark} <@{uid}> picked {LETTERS[i]}) {s['opts'][i]}")
    return "\n".join(lines)


def quiz_timeout_text(s):
    return f"🧠 **Quiz** · {s['q']}\n{quiz_options(s, reveal=True)}\nTime's up. Nobody got it this time."


class QuizView(discord.ui.View):
    def __init__(self, s):
        super().__init__(timeout=QUIZ_SECONDS + 60)
        self.s = s
        for i in range(4):
            btn = discord.ui.Button(label=str(i + 1), style=discord.ButtonStyle.primary, disabled=s["done"])
            btn.callback = self._make(i)
            self.add_item(btn)

    def _make(self, i):
        async def cb(interaction):
            await self.answer(interaction, i)
        return cb

    async def answer(self, interaction, i):
        s = self.s
        uid = interaction.user.id
        if s["done"]:
            return await interaction.response.send_message("This quiz is over.", ephemeral=True)
        if uid in s["attempts"]:
            return await interaction.response.send_message("You already answered this one.", ephemeral=True)
        s["attempts"][uid] = i
        if i != s["answer"]:
            return await interaction.response.send_message(
                f"{LETTERS[i]}) is not it. Your answer is locked in. "
                "Nobody's answers are shown until someone gets it right.",
                ephemeral=True)
        s["done"] = True
        s["winner"] = uid
        data = db()
        cr_add(cr_cfg(data), uid, QUIZ_REWARD)
        _bump(data, uid, "quiz_wins")
        save(data)
        QUIZZES.pop(s["channel"], None)
        await interaction.response.edit_message(content=quiz_reveal(s), view=QuizView(s))


async def expire_quiz(msg, s):
    await asyncio.sleep(QUIZ_SECONDS)
    if s["done"]:
        return
    s["done"] = True
    QUIZZES.pop(s["channel"], None)
    try:
        await msg.edit(content=quiz_timeout_text(s), view=None)
    except discord.HTTPException:
        pass


async def post_quiz(channel):
    """Posts a random quiz in a channel. Used by the manual command and by the automatic chat trigger."""
    if channel.id in QUIZZES:
        return
    data = db()
    bank = quiz_bank(data)
    save(data)
    if not bank:
        return await channel.send("There are no quiz questions yet. Add one with `quiz add`.")
    item = random.choice(bank)
    s = {"q": item["q"], "opts": item["opts"], "answer": LETTERS.index(item["answer"]),
         "attempts": {}, "winner": None, "done": False, "channel": channel.id}
    msg = await channel.send(content=quiz_text(s), view=QuizView(s))
    QUIZZES[channel.id] = s
    asyncio.create_task(expire_quiz(msg, s))


async def start_quiz(ctx):
    if ctx.channel.id in QUIZZES:
        return await ctx.send("A quiz is already running in this channel.")
    await post_quiz(ctx.channel)


@bot.hybrid_group(name="quiz", invoke_without_command=True)
async def quiz_group(ctx):
    """Starts a random quiz in this channel. Use quiz add, quiz list and quiz remove to manage questions."""
    await start_quiz(ctx)


@quiz_group.command(name="add")
@commands.has_permissions(manage_guild=True)
async def quiz_add(ctx, *, text: str):
    """Adds a question. Format: question | a | b | c | d | correct letter"""
    parts = [p.strip() for p in text.split("|")]
    if len(parts) != 6 or not parts[0] or not all(parts[1:5]):
        return await ctx.send("Use: `quiz add question | option a | option b | option c | option d | correct letter`")
    answer = parts[5].lower()
    if answer not in LETTERS:
        return await ctx.send("The correct letter must be a, b, c or d.")
    data = db()
    bank = quiz_bank(data)
    bank.append({"q": parts[0][:200], "opts": [o[:80] for o in parts[1:5]], "answer": answer})
    save(data)
    await ctx.send(f"Added question #{len(bank)}.")


@quiz_group.command(name="list")
async def quiz_list(ctx):
    bank = quiz_bank(db())
    lines = [f"**{i}.** {x['q']}" for i, x in enumerate(bank, start=1)]
    await ctx.send(embed=gold("Quiz questions", "\n".join(lines) or "No questions yet."))


@quiz_group.command(name="remove")
@commands.has_permissions(manage_guild=True)
async def quiz_remove(ctx, number: int):
    data = db()
    bank = quiz_bank(data)
    if not 1 <= number <= len(bank):
        return await ctx.send("No question with that number. See `quiz list`.")
    removed = bank.pop(number - 1)
    save(data)
    await ctx.send(f"Removed question {number}: {removed['q']}")


# ---------- automatic quizzes when chat is active ----------

AUTO_QUIZ_MESSAGES = 20      # messages in the active channel...
AUTO_QUIZ_WINDOW = 120       # ...within this many seconds
AUTO_QUIZ_COOLDOWN = 1200    # and at least this many seconds since the last automatic quiz
_chat_activity = {}          # channel id -> recent message times
_last_auto_quiz = {}         # channel id -> time of the last automatic quiz


@bot.listen("on_message")
async def quiz_auto_trigger(message):
    if message.author.bot or message.guild is None:
        return
    if message.content.startswith(M.guild_prefix(message.guild)):
        return
    c = cr_cfg(db())
    active = c.get("active")
    if not active or message.channel.id != active or not c.get("auto_quiz", True):
        return
    cid = message.channel.id
    now = time.time()
    times = [t for t in _chat_activity.get(cid, []) if now - t < AUTO_QUIZ_WINDOW]
    times.append(now)
    _chat_activity[cid] = times
    if len(times) < AUTO_QUIZ_MESSAGES:
        return
    if cid in QUIZZES or now - _last_auto_quiz.get(cid, 0) < AUTO_QUIZ_COOLDOWN:
        return
    _last_auto_quiz[cid] = now
    _chat_activity[cid] = []
    await post_quiz(message.channel)


@quiz_group.command(name="auto")
@commands.has_permissions(manage_guild=True)
async def quiz_auto(ctx, state: str):
    """Turns automatic quizzes on or off. Automatic quizzes only run in the active chat channel."""
    if state.lower() not in ("on", "off"):
        return await ctx.send("Use `quiz auto on` or `quiz auto off`.")
    data = db()
    cr_cfg(data)["auto_quiz"] = state.lower() == "on"
    save(data)
    await ctx.send(f"Automatic quizzes are now {state.lower()}.")


# ================================================================
# Re-apply each server's bot name on startup (premium servers only)
# ================================================================

@bot.listen("on_ready")
async def apply_server_identities():
    data = db()
    for gid, fd in data.get("features", {}).items():
        name = fd.get("identity", {}).get("username")
        guild = bot.get_guild(int(gid))
        if name and guild and M.is_premium(guild, None) and guild.me.user != username:
            try:
                await guild.me.edit(nick=username, reason="Restoring premium botuser")
            except discord.HTTPException:
                pass
