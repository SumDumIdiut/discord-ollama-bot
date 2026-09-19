# Amber Bot

A Discord bot that chats as a casual, human-sounding persona ("Amber"), backed by a local Ollama model. `prompt_server.py` runs a small Flask control panel (exposed via ngrok) for editing the bot's personality/prompt remotely.

## Running it

```powershell
./start.ps1
```

Needs Ollama running locally with a chat model pulled. `bot.py` is the Discord client; `prompt_server.py` is the optional remote-config server.

## Files

| File | Purpose |
|---|---|
| `bot.py` | Discord client — chat logic, single-instance lock via `bot.lock` |
| `prompt_server.py` | Flask + ngrok server for remotely editing the personality prompt |
| `prompt.txt` | The bot's current persona/system prompt |
| `CHECKLIST.md` | Open feature/behavior todos |
