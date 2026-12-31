# Discord bot

Optional. It asks who did a chore, logs vomiting, and makes a report for the vet.

## Setup

You need the alert webhook first. For the chore buttons, also set at least two names in `DRAWER_ROTATION`.

1. Open the [Discord Developer Portal](https://discord.com/developers/applications), choose **New Application** and give it a name.
2. Under **Installation**, set **Install Link** to **None** and save.
3. Under **Bot**, turn **Public Bot** off and save. Leave the "privileged" options off.
4. Still under **Bot**, choose **Reset Token** and copy the token. Treat it like a password.
5. Put it in `.env` as `DISCORD_BOT_TOKEN=...` and run `./setup.sh` again. On Unraid, fill in **Discord bot token** in the template.
6. The container log now shows an invite link. Open it and choose your server.

The bot finds the alert channel by itself. If the channel is private, add the bot to it. It only needs to view the channel and send messages, and it opens no ports.

## Report for the vet

Type `/vet` in the alert channel and pick a cat. You get a PDF with the cat's weight, visits, visit length and recent alerts, compared with what's usual for that cat. It asks about appetite and thirst. Medicine, food, when the problem started and other notes are optional. Only you see the report, unless you set `share` to True.

It isn't a diagnosis, and it can't tell urine from stool. If a cat is straining, or passing little or no urine, call a vet right away instead.

<details><summary>Adding a summary from your own program</summary>

Set `VET_SUMMARY_FOR` to the Discord user IDs that should get one. Your program must touch `summary/ready` in the data folder at least every 3 minutes. For those users' reports, the bot then writes `summary/ID.json` there, with numbers only, and waits up to 150 seconds for `summary/ID.txt`. The text goes at the top of the report, marked as written by AI. Without an answer, the report stays as it is.
</details>

## Log vomiting and hairballs

Type `/vomit` in the alert channel and pick the cat, what it was, whether there was blood, and when. Nothing is saved until you press **Save**. A short message then appears in the channel. For an hour after the last change it has buttons to correct or remove the entry.

You can add a note and a photo. The photo is only used in the vet report and never posted in the channel. It's kept in the `vomit` part of the data folder, made smaller and without its location. Discord handles the upload, like any file you send.

The log is in the `vomits` table and goes in the `/vet` report. It only knows what you enter, so some may be missing.

## "Who did it?" buttons

When the drawer is emptied or the litter topped up, the bot asks who did it, with one button per person. The answer is saved. If nobody answers, it counts as the turn of whoever was next.

**Extra turns are banked:** the next turn goes to whoever has done that chore the fewest times, up to 3 turns behind. The drawer and the litter have separate balances.

**Someone else did it?** Set `CHORE_HELPERS=Cat sitter` for an extra button. It's saved in the history but doesn't count as anyone's turn.

Tap another name to correct an answer. It asks you first, so a stray tap changes nothing. The buttons disappear an hour after the last answer, or after a day if nobody answers. The history is in the `chores` table, and the weekly report counts who did what.
