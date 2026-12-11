from __future__ import annotations

import discord

PURPLE = 0x8B5CF6


def clipped(value, limit):
    value = str(value)
    return value if len(value) <= limit else value[: max(0, limit - 2)] + "…"


def safe(value):
    return discord.utils.escape_markdown(str(value))


class Card(discord.ui.LayoutView):
    def __init__(self, title=None, *, color=PURPLE, timeout=None):
        super().__init__(timeout=timeout)
        self.box = discord.ui.Container(accent_color=color)
        super().add_item(self.box)
        if title:
            self.text("# " + safe(title))

    def text(self, text, *, limit=3800):
        remaining = min(limit, 3900 - self.content_length())
        if text and remaining > 4:
            self.box.add_item(discord.ui.TextDisplay(clipped(text, remaining)))
        return self

    def section(self, title, body, *, limit=1000):
        if self.total_children_count < 30:
            self.box.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
            self.text(f"## {title}\n{body}", limit=limit)
        return self

    def controls(self, *items):
        row = None
        for item in items:
            if isinstance(item, discord.ui.ActionRow):
                self.box.add_item(item)
                row = None
            elif isinstance(
                item,
                (discord.ui.Select, discord.ui.UserSelect, discord.ui.ChannelSelect, discord.ui.RoleSelect),
            ):
                self.box.add_item(discord.ui.ActionRow(item))
                row = None
            else:
                if row is None or len(row.children) == 5:
                    row = discord.ui.ActionRow()
                    self.box.add_item(row)
                row.add_item(item)
        return self


def from_embed(embed):
    card = Card(embed.title or "파티냥", color=embed.color.value if embed.color else PURPLE)
    if embed.description:
        card.text(embed.description)
    for field in embed.fields:
        card.section(field.name, field.value)
    return card


def custom_ids(message):
    def walk(item):
        if isinstance(item, dict):
            if item.get("custom_id"):
                yield item["custom_id"]
            for value in item.values():
                yield from walk(value)
        elif isinstance(item, list):
            for value in item:
                yield from walk(value)

    for component in getattr(message, "components", ()):
        yield from walk(component if isinstance(component, dict) else component.to_dict())


def matches_source(message, party_id):
    from .messages import matches_recruitment_footer

    if f"pp:{party_id}:roster" in set(custom_ids(message)):
        return True
    return any(matches_recruitment_footer(e.footer.text, party_id) for e in getattr(message, "embeds", ()))


def matches_reminder(message, party_id):
    ids = set(custom_ids(message))
    if f"pp:{party_id}:join" in ids and f"pp:{party_id}:roster" not in ids:
        return True
    return any(
        e.footer.text in {f"원본 모집 · {party_id}", f"파티냥 · 모집 알림 · {party_id}"}
        for e in getattr(message, "embeds", ())
    )
