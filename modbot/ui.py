from __future__ import annotations

import discord


class Paginator(discord.ui.View):
    """Previous / next buttons over a list of embeds. Only the person who opened it can use it."""

    def __init__(self, pages: list[discord.Embed], author_id: int, *, timeout: float = 180) -> None:
        super().__init__(timeout=timeout)
        self.pages = pages
        self.author_id = author_id
        self.index = 0
        self.message: discord.Message | discord.InteractionMessage | None = None
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.previous.disabled = self.index <= 0
        self.next.disabled = self.index >= len(self.pages) - 1
        self.counter.label = f"{self.index + 1}/{len(self.pages)}"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("This menu belongs to someone else.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="◀", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.index -= 1
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.pages[self.index], view=self)

    @discord.ui.button(label="1/1", style=discord.ButtonStyle.secondary, disabled=True)
    async def counter(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer()

    @discord.ui.button(label="▶", style=discord.ButtonStyle.secondary)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.index += 1
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.pages[self.index], view=self)

    async def on_timeout(self) -> None:
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


async def send_paged(
    interaction: discord.Interaction, pages: list[discord.Embed], *, ephemeral: bool = True
) -> None:
    """Send one embed, or a paginated view when there are several."""
    if len(pages) == 1:
        if interaction.response.is_done():
            await interaction.followup.send(embed=pages[0], ephemeral=ephemeral)
        else:
            await interaction.response.send_message(embed=pages[0], ephemeral=ephemeral)
        return

    view = Paginator(pages, interaction.user.id)
    if interaction.response.is_done():
        view.message = await interaction.followup.send(embed=pages[0], view=view, ephemeral=ephemeral, wait=True)
    else:
        await interaction.response.send_message(embed=pages[0], view=view, ephemeral=ephemeral)
        view.message = await interaction.original_response()


def build_pages(
    title: str,
    lines: list[str],
    *,
    per_page: int = 6,
    color: int = 0x5865F2,
    empty: str = "Nothing to show.",
    footer: str | None = None,
) -> list[discord.Embed]:
    """Chunk text entries into embeds of `per_page` entries each."""
    if not lines:
        return [discord.Embed(title=title, description=empty, color=color)]
    chunks = [lines[i : i + per_page] for i in range(0, len(lines), per_page)]
    pages = []
    for number, chunk in enumerate(chunks, start=1):
        embed = discord.Embed(title=title, description="\n\n".join(chunk), color=color)
        text = f"Page {number}/{len(chunks)}"
        embed.set_footer(text=f"{footer} • {text}" if footer else text)
        pages.append(embed)
    return pages


class _Confirm(discord.ui.View):
    def __init__(self, author_id: int, timeout: float) -> None:
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.value: bool | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("This prompt belongs to someone else.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.value = True
        await interaction.response.edit_message(content="Confirmed.", view=None)
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.value = False
        await interaction.response.edit_message(content="Cancelled.", view=None)
        self.stop()


async def ask_confirmation(interaction: discord.Interaction, prompt: str, *, timeout: float = 30) -> bool:
    """Show an ephemeral Confirm / Cancel prompt. Returns True only if the invoker confirmed in time."""
    view = _Confirm(interaction.user.id, timeout)
    await interaction.response.send_message(prompt, view=view, ephemeral=True)
    timed_out = await view.wait()
    if timed_out:
        try:
            await interaction.edit_original_response(content="Timed out — nothing was changed.", view=None)
        except discord.HTTPException:
            pass
        return False
    return bool(view.value)
