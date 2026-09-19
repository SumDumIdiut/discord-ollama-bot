import os
import json
import re
import time
import random
import subprocess
import requests
import threading
import sys
from datetime import datetime
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.rule import Rule
from rich.text import Text
from rich import box

console = Console()

# ── Lock file ────────────────────────────────────────────────────────────────
LOCK_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot.lock")

if os.path.exists(LOCK_FILE):
    try:
        with open(LOCK_FILE) as f:
            old_pid = int(f.read().strip())
        import signal
        os.kill(old_pid, signal.SIGTERM)
        time.sleep(1)
        console.print(f"[yellow]  Stopped previous instance (PID {old_pid})[/]")
    except Exception:
        pass
    os.remove(LOCK_FILE)

with open(LOCK_FILE, "w") as f:
    f.write(str(os.getpid()))

import atexit
atexit.register(lambda: os.remove(LOCK_FILE) if os.path.exists(LOCK_FILE) else None)

# ── File paths ───────────────────────────────────────────────────────────────
_dir = os.path.dirname(os.path.abspath(__file__))
PERSONALITY_FILE = os.path.join(_dir, "personality.json")
CHANNELS_FILE    = os.path.join(_dir, "channels.json")
HISTORY_FILE     = os.path.join(_dir, "history.json")

# ── Config ───────────────────────────────────────────────────────────────────
def _read_token() -> str:
    if os.getenv("DISCORD_USER_TOKEN"):
        return os.getenv("DISCORD_USER_TOKEN")
    try:
        with open(PERSONALITY_FILE, "r", encoding="utf-8") as _f:
            return json.load(_f).get("token", "")
    except Exception:
        return ""

BOT_TOKEN = _read_token()
OLLAMA_CHAT_URL = "http://localhost:11434/api/chat"
OLLAMA_MODEL   = "dolphin-llama3"
POLL_INTERVAL  = 2
MAX_HISTORY_BYTES = 10 * 1024 * 1024
DISCORD_EPOCH  = 1420070400000


# ── Load personality & channels ──────────────────────────────────────────────
def load_personality() -> dict:
    try:
        with open(PERSONALITY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"name": "Amber", "user_id": "", "trigger_names": ["amber"], "prompt": ""}


def save_personality(data: dict):
    with open(PERSONALITY_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def load_channels() -> list[str]:
    try:
        with open(CHANNELS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return [ch["id"] for ch in data.get("channels", [])]
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def discover_all_channels() -> list[dict]:
    """Return all text channels from every guild the user is in, plus open DMs."""
    headers = {"Authorization": BOT_TOKEN}
    channels = []

    # ── Guild channels ────────────────────────────────────────────────────────
    try:
        guilds = requests.get(
            "https://discord.com/api/v10/users/@me/guilds",
            headers=headers, timeout=10
        ).json()
    except Exception:
        guilds = []

    for guild in guilds:
        try:
            ch_list = requests.get(
                f"https://discord.com/api/v10/guilds/{guild['id']}/channels",
                headers=headers, timeout=10
            ).json()
            for ch in ch_list:
                if ch.get("type") == 0:  # 0 = text channel
                    channels.append({"id": ch["id"], "label": f"{guild['name']} / #{ch['name']}"})
        except Exception:
            pass

    # ── Open DMs ──────────────────────────────────────────────────────────────
    try:
        dms = requests.get(
            "https://discord.com/api/v10/users/@me/channels",
            headers=headers, timeout=10
        ).json()
        for dm in dms:
            if dm.get("type") in (1, 3):  # 1 = DM, 3 = group DM
                label = dm.get("name") or "DM"
                channels.append({"id": dm["id"], "label": label})
    except Exception:
        pass

    return channels


# ── Runtime state ────────────────────────────────────────────────────────────
channel_history: dict[str, list] = {}
def _init_last_prompt() -> str:
    try:
        with open(PERSONALITY_FILE, "r", encoding="utf-8") as _f:
            return json.load(_f).get("prompt", "").strip()
    except Exception:
        return ""

last_prompt: str = _init_last_prompt()

_paused         = False
_running        = True
_stats          = {"seen": 0, "replied": 0, "ignored": 0, "start": time.time()}
_active_channel: str | None = None   # only talk in one place at a time
_response_lock  = threading.Lock()
_last_response: dict[str, float] = {}  # channel_id -> timestamp of last response
_last_channel_msg: dict[str, dict] = {}  # channel_id -> most recent message seen (any author)
CONVO_TIMEOUT   = 300  # seconds before a conversation is considered over


# ── Logging helpers ──────────────────────────────────────────────────────────
def ts():
    return datetime.now().strftime("%H:%M:%S")

def log(msg: str):
    console.print(f"[dim]{ts()}[/]  {msg}")

def log_incoming(channel: str, user: str, content: str, triggered: bool):
    _stats["seen"] += 1
    tag = "[bold green]▶[/]" if triggered else "[dim]·[/]"
    console.print(f"[dim]{ts()}[/]  {tag}  [bold cyan]#{channel[:8]}[/]  [bold white]{user}[/]  {content}")

def log_reply(content: str):
    _stats["replied"] += 1
    preview = content[:100] + ("…" if len(content) > 100 else "")
    console.print(f"[dim]{ts()}[/]  [bold magenta]Amber »[/]  [italic]{preview}[/]")

def log_warn(msg: str):
    console.print(f"[dim]{ts()}[/]  [yellow]! {msg}[/]")

def log_error(msg: str):
    console.print(f"[dim]{ts()}[/]  [bold red]✗ {msg}[/]")


# ── UI ───────────────────────────────────────────────────────────────────────
def show_banner():
    p = load_personality()
    channels = load_channels()
    console.print()
    console.print(Panel(
        Text.from_markup(
            f"[bold magenta]  {p.get('name', 'Amber')}[/bold magenta]  [dim]— Discord AI Companion[/dim]\n\n"
            f"  [dim]model[/dim]    [cyan]{OLLAMA_MODEL}[/cyan]\n"
            f"  [dim]channels[/dim] [cyan]{len(channels)}[/cyan]\n"
            f"  [dim]triggers[/dim] [cyan]{', '.join(p.get('trigger_names', ['amber']))}[/cyan]  [dim]+[/dim] [cyan]@mention[/cyan]\n"
            f"  [dim]poll[/dim]     [cyan]{POLL_INTERVAL}s[/cyan]"
        ),
        border_style="magenta",
        padding=(1, 3),
    ))
    console.print("  [dim]type [white]help[/white] for commands[/dim]\n")


def show_help():
    t = Table(box=box.SIMPLE, show_header=False, padding=(0, 2), show_edge=False)
    t.add_column(style="bold cyan", no_wrap=True, width=12)
    t.add_column(style="white")
    t.add_row("help",      "Show this menu")
    t.add_row("status",    "Live stats — uptime, messages, replies")
    t.add_row("channels",  "List watched channels + history size")
    t.add_row("triggers",  "Show/edit name triggers")
    t.add_row("model",     "Show model info")
    t.add_row("pause",     "Stop replying to messages")
    t.add_row("resume",    "Resume replying")
    t.add_row("clear",     "Wipe conversation history")
    t.add_row("reload",    "Reload personality + channels from disk")
    t.add_row("quit",      "Shut down the bot")
    console.print(Panel(t, title="[bold]Commands[/bold]", border_style="dim cyan", padding=(0, 1)))


def show_status():
    p        = load_personality()
    channels = load_channels()
    uptime   = int(time.time() - _stats["start"])
    h, m, s  = uptime // 3600, (uptime % 3600) // 60, uptime % 60
    state    = "[bold yellow]PAUSED[/]" if _paused else "[bold green]RUNNING[/]"
    total    = sum(len(v) for v in channel_history.values())

    t = Table(box=box.SIMPLE, show_header=False, padding=(0, 2), show_edge=False)
    t.add_column(style="dim", no_wrap=True, width=14)
    t.add_column(style="bold white")
    t.add_row("state",    state)
    t.add_row("name",     p.get("name", "Amber"))
    t.add_row("user id",  p.get("user_id") or "[dim]unknown[/dim]")
    t.add_row("uptime",   f"{h:02d}:{m:02d}:{s:02d}")
    t.add_row("seen",     str(_stats["seen"]))
    t.add_row("replied",  str(_stats["replied"]))
    t.add_row("ignored",  str(_stats["ignored"]))
    t.add_row("channels", str(len(channels)))
    t.add_row("history",  f"{total} msgs / {len(channel_history)} channels")
    console.print(Panel(t, title="[bold]Status[/bold]", border_style="magenta", padding=(0, 1)))


def show_channels():
    channels_raw = []
    try:
        with open(CHANNELS_FILE, "r", encoding="utf-8") as f:
            channels_raw = json.load(f).get("channels", [])
    except Exception:
        pass

    t = Table(box=box.SIMPLE, show_header=True, padding=(0, 2), show_edge=False)
    t.add_column("Label",      style="white")
    t.add_column("Channel ID", style="cyan")
    t.add_column("Cached",     style="dim", justify="right")
    for ch in channels_raw:
        cid   = ch["id"]
        label = ch.get("label", "—")
        msgs  = len(channel_history.get(cid, []))
        t.add_row(label, cid, str(msgs))
    console.print(Panel(t, title="[bold]Channels[/bold]", border_style="cyan", padding=(0, 1)))


def show_triggers():
    p = load_personality()
    triggers = p.get("trigger_names", [])
    t = Table(box=box.SIMPLE, show_header=False, padding=(0, 2), show_edge=False)
    t.add_column(style="cyan")
    for tr in triggers:
        t.add_row(tr)
    t.add_row("[dim]@mention (always)[/dim]")
    console.print(Panel(t, title="[bold]Triggers[/bold]", border_style="cyan", padding=(0, 1)))


def show_model_info():
    console.print(Panel(
        f"  [dim]base[/dim]     [cyan]{OLLAMA_MODEL}[/cyan]\n"
        f"  [dim]custom[/dim]   [cyan]discord-bot[/cyan]\n"
        f"  [dim]api[/dim]      [cyan]{OLLAMA_CHAT_URL}[/cyan]",
        title="[bold]Model[/bold]", border_style="cyan", padding=(1, 2)
    ))


def command_loop():
    global _paused, _running
    while _running:
        try:
            line = sys.stdin.readline()
            if not line:
                break
        except (EOFError, KeyboardInterrupt):
            break
        cmd = line.strip().lower()
        if cmd in ("help", "?", "h"):
            show_help()
        elif cmd == "status":
            show_status()
        elif cmd == "channels":
            show_channels()
        elif cmd == "triggers":
            show_triggers()
        elif cmd == "model":
            show_model_info()
        elif cmd == "pause":
            _paused = True
            log_warn("Bot paused — not replying. Type [white]resume[/white] to continue.")
        elif cmd == "resume":
            _paused = False
            log("[green]Bot resumed.[/]")
        elif cmd == "reload":
            log("[cyan]Reloaded personality + channels from disk.[/]")
            show_banner()
        elif cmd in ("clear", "clearhistory"):
            console.print("[yellow]  Clear all history? (y/n):[/] ", end="")
            sys.stdout.flush()
            confirm = sys.stdin.readline().strip().lower()
            if confirm == "y":
                channel_history.clear()
                save_history()
                log("[cyan]History cleared.[/]")
            else:
                log("[dim]Cancelled.[/]")
        elif cmd in ("quit", "exit", "q"):
            _running = False
            log_warn("Shutting down…")
            sys.exit(0)
        elif cmd == "":
            pass
        else:
            console.print(f"  [dim]Unknown command [white]{cmd}[/white] — type [white]help[/white][/]")


# ── Trigger check ────────────────────────────────────────────────────────────
# Common sentence-starter words that look like names but aren't
_NOT_NAMES = {
    "yes", "no", "ok", "okay", "well", "so", "honestly", "actually", "anyway",
    "wait", "hmm", "nah", "yeah", "sure", "lol", "ngl", "tbh", "imo", "idk",
    "omg", "wtf", "bruh", "bro", "dude", "man", "ugh", "wow", "oh", "ah",
    "nice", "cool", "true", "right", "exactly", "basically", "literally",
    "seriously", "obviously", "clearly", "lowkey", "fr", "rn", "yo", "hey",
    "what", "not", "good", "just", "also", "but", "and", "if", "then",
}

def addressed_to_other(content: str) -> bool:
    """Return True if the message opens by addressing a third party by name."""
    p = load_personality()
    my_names = {p.get("name", "Amber").lower()} | {t.lower() for t in p.get("trigger_names", [])}
    text = content.strip().lower()

    # Pattern 1: "name," at start — comma is a strong direct-address signal
    # e.g. "Dominic, what's up" / "oliver, did you see that"
    m = re.match(r'^(\w+)\s*,', text)
    if m:
        word = m.group(1)
        if word not in _NOT_NAMES and word not in my_names:
            return True

    # Pattern 2: "yo/hey/oh name" at start
    # e.g. "yo jake" / "oh oliver btw" / "hey dominic"
    m = re.match(r'^(?:yo|hey|oh)\s+(\w+)', text)
    if m:
        word = m.group(1)
        if word not in my_names:
            return True

    return False


def should_respond(content: str, my_id: str) -> bool:
    """Return True if the message pings Amber or contains the bot's name / extra triggers."""
    # @mention, @everyone, @here
    if f"<@{my_id}>" in content or f"<@!{my_id}>" in content:
        return True
    if "@everyone" in content or "@here" in content:
        return True
    p = load_personality()
    lower = content.lower()
    # The name field is always a trigger
    if p.get("name", "").lower() in lower:
        return True
    # Any extra triggers listed in trigger_names
    for trigger in p.get("trigger_names", []):
        if trigger.lower() in lower:
            return True
    return False


# ── Context analysis ─────────────────────────────────────────────────────────
def context_check(channel_id: str, username: str, message: str) -> bool:
    """
    Specialised relevance analyser. Builds a rich picture of the conversation
    and asks a dedicated model whether Amber should engage.
    """
    p      = load_personality()
    name   = p.get("name", "Amber")
    hist   = channel_history.get(channel_id, [])

    # Summarise recent speakers and what Amber last said
    recent        = hist[-12:]
    amber_msgs    = [m["content"] for m in hist if m.get("role") == "assistant"]
    last_amber    = amber_msgs[-1] if amber_msgs else None
    last_speaker  = None
    for m in reversed(hist):
        if m.get("role") == "user":
            # content is stored as "username: text"
            last_speaker = m["content"].split(":")[0].strip()
            break

    # Build a compact transcript for the model to read
    transcript_lines = []
    for m in recent:
        role    = m.get("role", "user")
        content = m.get("content", "")
        label   = name if role == "assistant" else content.split(":")[0]
        text    = content if role == "assistant" else ":".join(content.split(":")[1:]).strip()
        transcript_lines.append(f"[{label}]: {text}")
    transcript = "\n".join(transcript_lines) if transcript_lines else "(no history yet)"

    last_amber_line   = f"\n## {name}'s last message:\n{last_amber}" if last_amber else ""
    last_speaker_line = f"\n## Last person to speak (before new message):\n{last_speaker}" if last_speaker else ""

    system_prompt = f"""You are a sharp social-context analyser for a Discord group chat.
Your only job is to decide whether {name} should respond to a new message.

## Who is {name}?
A real-seeming human participant in this chat. She has her own personality and opinions.
She should jump in when the conversation is relevant to her — not on every single message.

## Recent conversation transcript:
{transcript}{last_amber_line}{last_speaker_line}

## Decision rules — reply RESPOND if ANY of these are true:
- The new message is a direct or implicit reply to something {name} just said
- The sender ({username}) is continuing a back-and-forth they were having with {name}
- The message references the topic {name} was discussing (even without naming her)
- The message is a one-word / short reaction clearly responding to {name}'s last message
- The message asks a question that fits the current topic {name} is part of
- The message is @everyone or @here

## Reply IGNORE if ANY of these are true:
- The message starts with or directly addresses another person by name (e.g. "Yo Jake", "dominic,", "@someone else")
- The message is clearly a side conversation between other people that {name} has no part in
- The topic has completely changed and has no link to what {name} said or the conversation she was in
- The message is clearly not expecting a response from {name}

## Output format:
Reply with exactly one word: RESPOND or IGNORE
No explanation. No punctuation. Just the word."""

    check_messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user",   "content": f"New message from {username}: {message}"},
    ]

    try:
        context_model = p.get("context_model", OLLAMA_MODEL)
        r = requests.post(OLLAMA_CHAT_URL, json={
            "model":    context_model,
            "messages": check_messages,
            "stream":   False,
            "options":  {"temperature": 0.1},  # keep it deterministic
        }, timeout=20)
        r.raise_for_status()
        answer = r.json()["message"]["content"].strip().upper()
        result = "RESPOND" in answer
        log(f"[dim]context → [{'green' if result else 'red'}]{'RESPOND' if result else 'IGNORE'}[/][/]")
        return result
    except Exception as e:
        log_warn(f"Context check failed: {e}")
        return False


# ── Core logic ───────────────────────────────────────────────────────────────
def history_size(msgs: list) -> int:
    return sum(len(m["content"].encode()) for m in msgs)


def trim_history(msgs: list) -> list:
    while msgs and history_size(msgs) > MAX_HISTORY_BYTES:
        msgs.pop(0)
    return msgs


def load_history():
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            for channel_id, msgs in data.items():
                channel_history[channel_id] = trim_history(msgs)
        log(f"[dim]Loaded history for {len(channel_history)} channel(s).[/]")
    except (FileNotFoundError, json.JSONDecodeError):
        pass


def save_history():
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(channel_history, f)


def generate_nonce() -> str:
    ms = int(time.time() * 1000)
    return str((ms - DISCORD_EPOCH) << 22 | random.randint(0, (1 << 22) - 1))


def get_my_user_id() -> str:
    r = requests.get("https://discord.com/api/v10/users/@me", headers={"Authorization": BOT_TOKEN})
    r.raise_for_status()
    return r.json()["id"]


_channel_member_cache: dict[str, int] = {}

def get_channel_member_count(channel_id: str) -> int:
    """Return how many members can see this channel (cached)."""
    if channel_id in _channel_member_cache:
        return _channel_member_cache[channel_id]
    try:
        r = requests.get(
            f"https://discord.com/api/v10/channels/{channel_id}",
            headers={"Authorization": BOT_TOKEN}, timeout=10
        )
        r.raise_for_status()
        ch = r.json()
        ch_type = ch.get("type", 0)

        if ch_type == 1:
            # DM — always exactly 2
            count = 2
        elif ch_type == 3:
            # Group DM — recipients + self
            count = len(ch.get("recipients", [])) + 1
        else:
            # Guild text channel — fetch guild member count
            guild_id = ch.get("guild_id")
            if guild_id:
                g = requests.get(
                    f"https://discord.com/api/v10/guilds/{guild_id}?with_counts=true",
                    headers={"Authorization": BOT_TOKEN}, timeout=10
                )
                count = g.json().get("approximate_member_count", 99)
            else:
                count = 99

        _channel_member_cache[channel_id] = count
        return count
    except Exception:
        return 99


def get_messages(channel_id: str, after: str = None) -> list:
    params = {"limit": 10}
    if after:
        params["after"] = after
    r = requests.get(
        f"https://discord.com/api/v10/channels/{channel_id}/messages",
        headers={"Authorization": BOT_TOKEN},
        params=params,
    )
    r.raise_for_status()
    return r.json()


def send_message(content: str, channel_id: str, reply_to: str = None) -> dict:
    payload = {
        "mobile_network_type": "unknown",
        "content": content,
        "nonce": generate_nonce(),
        "tts": False,
        "flags": 0,
    }
    if reply_to:
        payload["message_reference"] = {"message_id": reply_to}
    r = requests.post(
        f"https://discord.com/api/v10/channels/{channel_id}/messages",
        headers={"Authorization": BOT_TOKEN, "Content-Type": "application/json"},
        json=payload,
    )
    r.raise_for_status()
    return r.json()


def load_system_prompt() -> str:
    p = load_personality()
    return p.get("prompt", "").strip()


# ── Typing / multi-message ────────────────────────────────────────────────────
def split_response(text: str) -> list[str]:
    """Split a reply into natural human-sized message chunks."""
    # Split on sentence endings, ellipses, or line breaks
    parts = re.split(r'(?<=[.!?…])\s+|\n+', text.strip())
    chunks, buf = [], ""
    for part in parts:
        if not part.strip():
            continue
        if len(buf) + len(part) + 1 <= 120:
            buf = (buf + " " + part).strip()
        else:
            if buf:
                chunks.append(buf)
            buf = part.strip()
    if buf:
        chunks.append(buf)
    return chunks or [text]


def typing_delay(text: str) -> float:
    """Simulate realistic typing speed (~55 WPM)."""
    return max(0.6, min(len(text) / 7.0, 4.5))


def send_typing(channel_id: str):
    try:
        requests.post(
            f"https://discord.com/api/v10/channels/{channel_id}/typing",
            headers={"Authorization": BOT_TOKEN},
            timeout=5,
        )
    except Exception:
        pass


def send_with_typing(reply: str, channel_id: str, reply_to: str = None):
    """Send reply as multiple natural chunks with realistic typing delays."""
    chunks = split_response(reply)
    for i, chunk in enumerate(chunks):
        # Keep refreshing the typing indicator every 8s until message is sent
        delay = typing_delay(chunk)
        elapsed = 0.0
        send_typing(channel_id)
        while elapsed < delay:
            step = min(8.0, delay - elapsed)
            time.sleep(step)
            elapsed += step
            if elapsed < delay:
                send_typing(channel_id)
        send_message(chunk, channel_id, reply_to=reply_to if i == 0 else None)
        if i < len(chunks) - 1:
            time.sleep(random.uniform(0.4, 1.0))


# ── Friend requests ───────────────────────────────────────────────────────────
def accept_friend_requests():
    try:
        r = requests.get(
            "https://discord.com/api/v10/users/@me/relationships",
            headers={"Authorization": BOT_TOKEN},
            timeout=10,
        )
        r.raise_for_status()
        for rel in r.json():
            if rel.get("type") == 3:  # 3 = incoming friend request
                uid = rel["id"]
                requests.put(
                    f"https://discord.com/api/v10/users/@me/relationships/{uid}",
                    headers={"Authorization": BOT_TOKEN, "Content-Type": "application/json"},
                    json={},
                    timeout=10,
                )
                log(f"[green]Accepted friend request from {rel['user']['username']}[/]")
    except Exception:
        pass


def rebuild_model(prompt: str):
    modelfile = f'FROM dolphin-llama3\nSYSTEM """{prompt}"""'
    modelfile_path = os.path.join(_dir, "Modelfile")
    with open(modelfile_path, "w", encoding="utf-8") as f:
        f.write(modelfile)
    log("[yellow]Rebuilding model with updated prompt…[/]")
    subprocess.run(["ollama", "create", "discord-bot", "-f", modelfile_path], check=True)
    log("[green]Model rebuilt.[/]")



def log_message(channel_id: str, username: str, message: str, role: str = "user"):
    if channel_id not in channel_history:
        channel_history[channel_id] = []
    channel_history[channel_id].append({"role": role, "content": f"{username}: {message}"})
    trim_history(channel_history[channel_id])
    save_history()


def ask_ollama(channel_id: str, username: str, message: str) -> str:
    global last_prompt

    raw_prompt = load_system_prompt()
    if raw_prompt != last_prompt:
        log("[yellow]Prompt changed — clearing history and rebuilding model.[/]")
        channel_history.clear()
        save_history()
        rebuild_model(raw_prompt)
        last_prompt = raw_prompt

    log_message(channel_id, username, message, role="user")
    injected = list(channel_history[channel_id])

    for attempt in range(5):
        try:
            r = requests.post(OLLAMA_CHAT_URL, json={
                "model": "discord-bot",
                "messages": injected,
                "stream": False,
            }, timeout=120)
            r.raise_for_status()
            break
        except (requests.ConnectionError, requests.Timeout):
            log_warn(f"Ollama unreachable, retrying ({attempt+1}/5)…")
            ensure_ollama()
            time.sleep(2)
    else:
        return "(error: could not reach Ollama)"

    reply = r.json()["message"]["content"]
    # Strip self-prefix if the model echoes "Amber: ..." format
    bot_name = load_personality().get("name", "Amber")
    for prefix in (f"{bot_name}: ", f"{bot_name}:"):
        if reply.lower().startswith(prefix.lower()):
            reply = reply[len(prefix):]
            break
    channel_history[channel_id].append({"role": "assistant", "content": reply})
    trim_history(channel_history[channel_id])
    save_history()
    return reply


def watch():
    load_history()

    log("[dim]Connecting to Discord…[/]")
    my_id = get_my_user_id()
    log(f"[green]Logged in[/]  user ID [cyan]{my_id}[/]")

    # Persist user_id into personality.json if it's missing
    p = load_personality()
    if not p.get("user_id"):
        p["user_id"] = my_id
        save_personality(p)
        log("[dim]Saved user ID to personality.json[/]")

    def register_channels(last_ids: dict):
        """Discover all channels and add any new ones to last_ids."""
        found   = discover_all_channels()
        manual  = load_channels()
        # Merge: manual list takes priority, then auto-discovered
        all_ids = {ch["id"]: ch["label"] for ch in found}
        for cid in manual:
            all_ids.setdefault(cid, cid)

        added = 0
        for cid, label in all_ids.items():
            if cid not in last_ids:
                try:
                    msgs = get_messages(cid)
                    last_ids[cid] = msgs[0]["id"] if msgs else None
                    log(f"[green]Watching[/]  [cyan]{label}[/]")
                    added += 1
                except Exception:
                    pass
        return added

    last_ids: dict = {}
    register_channels(last_ids)
    log(f"[dim]Watching {len(last_ids)} channel(s).[/]")

    console.print()
    console.print(Rule(style="dim"))
    console.print()

    friend_check_counter = 0
    rescan_counter       = 0

    while _running:
        time.sleep(POLL_INTERVAL)
        if _paused:
            continue

        # Check friend requests every ~30 seconds
        friend_check_counter += 1
        if friend_check_counter >= (30 // POLL_INTERVAL):
            friend_check_counter = 0
            accept_friend_requests()

        # Re-scan for new channels every ~5 seconds
        rescan_counter += 1
        if rescan_counter >= (5 // POLL_INTERVAL):
            rescan_counter = 0
            added = register_channels(last_ids)
            if added:
                log(f"[dim]Found {added} new channel(s). Now watching {len(last_ids)} total.[/]")

        for channel_id in list(last_ids.keys()):
            try:
                new_messages = get_messages(channel_id, after=last_ids[channel_id])
                for msg in reversed(new_messages):
                    last_ids[channel_id] = msg["id"]
                    if msg["author"]["id"] == my_id:
                        continue

                    content  = msg["content"]
                    username = msg["author"]["username"]

                    # Skip pure URLs
                    stripped = content.strip()
                    if stripped.startswith("http://") or stripped.startswith("https://"):
                        if len(stripped.split()) == 1:
                            continue

                    # If this is a reply to someone other than Amber, always ignore
                    ref = msg.get("referenced_message")
                    if ref and ref.get("author", {}).get("id") != my_id:
                        log_incoming(channel_id, username, content, False)
                        _stats["ignored"] += 1
                        continue

                    # If message opens by addressing a third party, always ignore
                    if addressed_to_other(content):
                        log_incoming(channel_id, username, content, False)
                        _stats["ignored"] += 1
                        continue

                    # Always respond if the message is a direct reply to Amber
                    if ref and ref.get("author", {}).get("id") == my_id:
                        triggered = True
                    elif get_channel_member_count(channel_id) == 2:
                        triggered = True
                    else:
                        triggered = should_respond(content, my_id)

                    # Fast path: same person replying after Amber spoke
                    if not triggered:
                        elapsed = time.time() - _last_response.get(channel_id, 0)
                        if elapsed < CONVO_TIMEOUT and channel_history.get(channel_id):
                            hist = channel_history[channel_id]
                            if hist and hist[-1].get("role") == "assistant":
                                last_user_entry = next(
                                    (m for m in reversed(hist[:-1]) if m.get("role") == "user"), None
                                )
                                last_user = last_user_entry["content"].split(":")[0].strip() if last_user_entry else None
                                if last_user and last_user.lower() == username.lower():
                                    if elapsed < 120:
                                        triggered = True
                                    else:
                                        triggered = context_check(channel_id, username, content)

                    # Suppress if the previous message was a question directed at someone else.
                    # e.g. "oliver hows your day?" → "good" — Amber shouldn't claim that "good".
                    if triggered and not should_respond(content, my_id):
                        prev = _last_channel_msg.get(channel_id)
                        if prev and prev.get("author", {}).get("id") != my_id:
                            prev_content = prev.get("content", "")
                            if prev_content.rstrip().endswith("?") and addressed_to_other(prev_content):
                                triggered = False

                    _last_channel_msg[channel_id] = msg
                    log_incoming(channel_id, username, content, triggered)

                    if not triggered:
                        _stats["ignored"] += 1
                        continue

                    # Only respond in one place at a time
                    if not _response_lock.acquire(blocking=False):
                        log(f"[dim]Already responding elsewhere — skipping.[/]")
                        continue

                    global _active_channel
                    _active_channel = channel_id
                    try:
                        log("[dim]Thinking…[/]")
                        reply = ask_ollama(channel_id, username, content)
                        if reply is None:
                            continue
                        send_with_typing(reply, channel_id, reply_to=msg["id"])
                        log_reply(reply)
                        _last_response[channel_id] = time.time()
                    finally:
                        _active_channel = None
                        _response_lock.release()

            except requests.HTTPError as e:
                if e.response.status_code == 401:
                    log_error("Token invalid or expired. Get a new token and restart.")
                    return
                log_error(f"Channel {channel_id}: {e}")
            except Exception as e:
                log_error(f"Channel {channel_id}: {e}")


def list_ollama_models() -> list[str]:
    r = requests.get("http://localhost:11434/api/tags", timeout=5)
    r.raise_for_status()
    return [m["name"] for m in r.json().get("models", [])]


def ensure_ollama():
    # Try to get model list directly — this is the real readiness check
    try:
        models = list_ollama_models()
        log("[green]Ollama running.[/]")
    except Exception:
        log("[yellow]Starting Ollama…[/]")
        subprocess.Popen(["ollama", "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        models = None
        for _ in range(20):
            time.sleep(1)
            try:
                models = list_ollama_models()
                log("[green]Ollama started.[/]")
                break
            except Exception:
                pass
        if models is None:
            raise RuntimeError("Ollama failed to start after 20 seconds.")
        models = list_ollama_models()
        log(f"[dim]Models: {', '.join(models)}[/]")

    if not any(m == OLLAMA_MODEL or m.startswith(OLLAMA_MODEL + ":") for m in models):
        log(f"[yellow]Pulling {OLLAMA_MODEL}… (this may take a while)[/]")
        subprocess.run(["ollama", "pull", OLLAMA_MODEL], check=True)
        log("[green]Model ready.[/]")

    if not any(m == "discord-bot" or m.startswith("discord-bot:") for m in models):
        rebuild_model(load_system_prompt())


if __name__ == "__main__":
    show_banner()
    threading.Thread(target=command_loop, daemon=True).start()
    try:
        ensure_ollama()
        watch()
    except KeyboardInterrupt:
        log_warn("Interrupted.")
    except Exception as e:
        log_error(str(e))
        raise
