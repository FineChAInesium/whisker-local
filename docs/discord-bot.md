# "Who did it?" buttons

Optional. When the drawer is emptied or the litter topped up, a small Discord bot asks who did it, with one button per person. The answer is saved. If nobody answers, it counts as the turn of whoever was next.

You need the alert webhook and at least two names in `DRAWER_ROTATION` first.

1. Open the [Discord Developer Portal](https://discord.com/developers/applications), choose **New Application** and give it a name.
2. Under **Installation**, set **Install Link** to **None** and save.
3. Under **Bot**, turn **Public Bot** off and save. Leave the "privileged" options off.
4. Still under **Bot**, choose **Reset Token** and copy the token. Treat it like a password.
5. Put it in `.env` as `DISCORD_BOT_TOKEN=...` and run `./setup.sh` again. On Unraid, fill in **Discord bot token** in the template.
6. The container log now shows an invite link. Open it and choose your server.

The bot finds the alert channel by itself. If the channel is private, add the bot to it. It only needs to view the channel and send messages, and it opens no ports.

**Extra turns are banked:** the next turn goes to whoever has done that chore the fewest times, up to 3 turns behind. The drawer and the litter have separate balances.

**Someone else did it?** Set `CHORE_HELPERS=Cat sitter` for an extra button. It's saved in the history but doesn't count as anyone's turn.

Tap another name to correct an answer. It asks you first, so a stray tap changes nothing. The buttons disappear an hour after the last answer, or after a day if nobody answers. The history is in the `chores` table, and the weekly report counts who did what.
