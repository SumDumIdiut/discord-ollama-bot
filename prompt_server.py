import os
import sys
import json
import time
import logging
import threading
import webbrowser
import subprocess
from datetime import datetime

from flask import Flask, request, jsonify
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich import box
from pyngrok import ngrok, conf

# ── Paths ─────────────────────────────────────────────────────────────────────
DIR              = os.path.dirname(os.path.abspath(__file__))
PERSONALITY_FILE = os.path.join(DIR, "personality.json")
HISTORY_FILE     = os.path.join(DIR, "history.json")
CHECKLIST_FILE   = os.path.join(DIR, "checklist.json")

# ── App ───────────────────────────────────────────────────────────────────────
app = Flask(__name__)
logging.getLogger("werkzeug").setLevel(logging.ERROR)

console   = Console()
_ngrok_url = None
_start    = time.time()
_running  = True


# ── Helpers ───────────────────────────────────────────────────────────────────
def ts():
    return datetime.now().strftime("%H:%M:%S")

def log(msg):      console.print(f"[dim]{ts()}[/]  {msg}")
def log_warn(msg): console.print(f"[dim]{ts()}[/]  [yellow]! {msg}[/]")
def log_err(msg):  console.print(f"[dim]{ts()}[/]  [bold red]✗ {msg}[/]")

def read_personality():
    try:
        with open(PERSONALITY_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"name": "Amber", "user_id": "", "trigger_names": [], "prompt": ""}

def write_personality(data):
    with open(PERSONALITY_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


# ── Banner ────────────────────────────────────────────────────────────────────
def show_banner():
    console.print()
    console.print(Panel(
        f"  [bold magenta]Amber[/bold magenta]  [dim]— Control Panel[/dim]\n\n"
        f"  [dim]local[/dim]  [bold cyan]http://localhost:5000[/bold cyan]\n"
        f"  [dim]ngrok[/dim]  [dim]starting…[/dim]",
        border_style="magenta", padding=(1, 3),
    ))
    console.print("  [dim]type [white]help[/white] for commands[/dim]\n")


# ── Commands ──────────────────────────────────────────────────────────────────
def show_help():
    t = Table(box=box.SIMPLE, show_header=False, padding=(0, 2), show_edge=False)
    t.add_column(style="bold cyan", no_wrap=True, width=10)
    t.add_column(style="white")
    t.add_row("help",   "Show this menu")
    t.add_row("open",   "Open control panel in browser")
    t.add_row("ngrok",  "Show public ngrok URL")
    t.add_row("status", "Uptime, history, prompt info")
    t.add_row("prompt", "Print current system prompt")
    t.add_row("clear",  "Wipe conversation history")
    t.add_row("quit",   "Stop the server")
    console.print(Panel(t, title="[bold]Commands[/bold]", border_style="dim cyan", padding=(0, 1)))


def show_status():
    up = int(time.time() - _start)
    h, m, s = up // 3600, (up % 3600) // 60, up % 60
    p = read_personality()
    try:
        prompt_len = len(p.get("prompt", ""))
    except Exception:
        prompt_len = 0
    try:
        with open(HISTORY_FILE) as f:
            hist = json.load(f)
        h_msgs = sum(len(v) for v in hist.values())
        h_ch   = len(hist)
    except Exception:
        h_msgs = h_ch = 0

    t = Table(box=box.SIMPLE, show_header=False, padding=(0, 2), show_edge=False)
    t.add_column(style="dim", no_wrap=True, width=12)
    t.add_column(style="bold white")
    t.add_row("uptime",  f"{h:02d}:{m:02d}:{s:02d}")
    t.add_row("local",   "http://localhost:5000")
    t.add_row("ngrok",   _ngrok_url or "[dim]not connected[/dim]")
    t.add_row("prompt",  f"{prompt_len} chars")
    t.add_row("history", f"{h_msgs} msgs / {h_ch} channels")
    console.print(Panel(t, title="[bold]Status[/bold]", border_style="magenta", padding=(0, 1)))


def command_loop():
    global _running
    while _running:
        try:
            line = sys.stdin.readline()
            if not line:
                break
        except (EOFError, KeyboardInterrupt):
            break
        cmd = line.strip().lower()
        if cmd in ("help", "?"):
            show_help()
        elif cmd == "open":
            webbrowser.open("http://localhost:5000")
            log("[cyan]Opened in browser.[/]")
        elif cmd == "ngrok":
            if _ngrok_url:
                console.print(f"\n  [bold cyan]{_ngrok_url}[/bold cyan]\n")
            else:
                log_warn("ngrok URL not ready yet.")
        elif cmd == "status":
            show_status()
        elif cmd == "prompt":
            txt = read_personality().get("prompt", "").strip()
            if txt:
                console.print(Panel(txt, title="System Prompt", border_style="dim", padding=(1, 2)))
            else:
                log_warn("No prompt set.")
        elif cmd in ("clear", "clearhistory"):
            console.print("[yellow]  Clear all history? (y/n):[/] ", end="")
            sys.stdout.flush()
            if sys.stdin.readline().strip().lower() == "y":
                if os.path.exists(HISTORY_FILE):
                    os.remove(HISTORY_FILE)
                log("[cyan]History cleared.[/]")
            else:
                log("[dim]Cancelled.[/]")
        elif cmd in ("quit", "exit", "q"):
            _running = False
            log_warn("Shutting down…")
            sys.exit(0)
        elif cmd:
            console.print(f"  [dim]Unknown: [white]{cmd}[/white] — type [white]help[/white][/]")


# ── ngrok ─────────────────────────────────────────────────────────────────────
def start_ngrok():
    global _ngrok_url
    p = read_personality()
    token = p.get("ngrok_token", "").strip()
    if not token:
        log_warn("No ngrok_token in personality.json — skipping ngrok.")
        return
    try:
        # Kill any existing ngrok processes (pyngrok or otherwise)
        ngrok.kill()
        subprocess.run(
            ["powershell", "-Command", "Get-Process ngrok -ErrorAction SilentlyContinue | Stop-Process -Force"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        time.sleep(1)
        conf.get_default().auth_token = token
        tunnel = ngrok.connect(5000, "http")
        _ngrok_url = tunnel.public_url.replace("http://", "https://")
        console.print(f"\n  [bold white]ngrok[/bold white]  [bold cyan]{_ngrok_url}[/bold cyan]\n")
    except Exception as e:
        log_err(f"ngrok: {e}")


# ── Flask routes ──────────────────────────────────────────────────────────────
PAGE = """<!DOCTYPE html>
<html>
<head>
    <title>Amber — Control Panel</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; }
        body {
            background: #0f0f1a; color: #e0e0f0;
            font-family: 'Segoe UI', sans-serif;
            min-height: 100vh; display: flex; gap: 20px; padding: 30px 24px;
        }
        .sidebar {
            width: 260px; flex-shrink: 0; background: #1a1a2e;
            border-radius: 16px; padding: 20px; border: 1px solid #2a2a45;
            display: flex; flex-direction: column; gap: 12px; height: fit-content;
        }
        .sidebar h2 { font-size: 0.95rem; color: #c4b5fd; font-weight: 600; letter-spacing: 0.5px; }
        .add-row { display: flex; gap: 6px; }
        .add-row input {
            flex: 1; background: #0f0f1a; border: 1px solid #2a2a45;
            border-radius: 7px; padding: 7px 10px; color: #e0e0f0; font-size: 0.85rem;
        }
        .add-row input:focus { outline: none; border-color: #a29bfe; }
        .add-row button {
            background: #a29bfe; color: #0f0f1a; border: none;
            border-radius: 7px; padding: 7px 11px; font-weight: 700; cursor: pointer; font-size: 1rem;
        }
        .add-row button:hover { opacity: 0.85; }
        .checklist { display: flex; flex-direction: column; gap: 6px; }
        .check-item {
            display: flex; align-items: center; gap: 9px;
            background: #0f0f1a; border-radius: 8px;
            padding: 8px 10px; border: 1px solid #2a2a45;
        }
        .check-item input[type=checkbox] { accent-color: #a29bfe; width: 15px; height: 15px; cursor: pointer; flex-shrink: 0; }
        .check-item span { flex: 1; font-size: 0.85rem; line-height: 1.3; word-break: break-word; cursor: pointer; }
        .check-item.done span { text-decoration: line-through; color: #555; }
        .check-item .del { background: none; border: none; color: #444; cursor: pointer; font-size: 0.95rem; padding: 0 2px; flex-shrink: 0; }
        .check-item .del:hover { color: #ff7675; }
        .main { flex: 1; display: flex; flex-direction: column; gap: 16px; }
        .card {
            background: #1a1a2e; border-radius: 16px; padding: 28px;
            box-shadow: 0 8px 32px rgba(0,0,0,0.4); border: 1px solid #2a2a45;
            display: flex; flex-direction: column; gap: 16px;
        }
        .header { display: flex; align-items: center; gap: 10px; }
        .dot { width: 10px; height: 10px; border-radius: 50%; background: #a29bfe; }
        h1 { font-size: 1.3rem; color: #c4b5fd; font-weight: 600; letter-spacing: 0.5px; }
        label { font-size: 0.78rem; color: #888; text-transform: uppercase; letter-spacing: 1px; }
        textarea {
            width: 100%; height: 280px; background: #0f0f1a; color: #e0e0f0;
            border: 1px solid #2a2a45; border-radius: 10px; padding: 14px;
            font-size: 0.95rem; resize: vertical; line-height: 1.6; font-family: inherit;
            transition: border-color 0.2s;
        }
        textarea:focus { outline: none; border-color: #a29bfe; }
        .row { display: flex; gap: 10px; align-items: center; }
        .status { flex: 1; font-size: 0.82rem; color: #666; min-height: 1.2em; transition: color 0.2s; }
        .status.saving { color: #fdcb6e; }
        .status.saved  { color: #55efc4; }
        .status.cleared { color: #74b9ff; }
        button.save { background: #a29bfe; color: #0f0f1a; border: none; padding: 10px 20px; border-radius: 8px; font-size: 0.88rem; font-weight: 600; cursor: pointer; }
        button.save:hover { opacity: 0.85; }
        button.clr  { background: #2a2a45; color: #ff7675; border: 1px solid #ff7675; padding: 10px 20px; border-radius: 8px; font-size: 0.88rem; font-weight: 600; cursor: pointer; }
        button.clr:hover { opacity: 0.85; }
        .divider { height: 1px; background: #2a2a45; }
        .hint { font-size: 0.78rem; color: #555; }
    </style>
</head>
<body>
    <div class="sidebar">
        <h2>Checklist</h2>
        <div class="add-row">
            <input id="new-item" type="text" placeholder="Add item…" onkeydown="if(event.key==='Enter')addItem()">
            <button onclick="addItem()">+</button>
        </div>
        <div class="checklist" id="checklist"></div>
    </div>
    <div class="main">
        <div class="card">
            <div class="header"><div class="dot"></div><h1>Amber — Control Panel</h1></div>
            <label>System Prompt</label>
            <textarea id="prompt">PROMPT_PLACEHOLDER</textarea>
            <div class="row">
                <span class="status" id="status">auto-saves as you type</span>
                <button class="save" onclick="saveNow()">Save</button>
                <button class="clr"  onclick="clearHistory()">Clear History</button>
            </div>
            <div class="divider"></div>
            <span class="hint">Changes apply to the next message. Clearing history resets conversation context.</span>
        </div>
    </div>
    <script>
        const ta = document.getElementById('prompt');
        const status = document.getElementById('status');
        let timer;
        ta.addEventListener('input', () => {
            clearTimeout(timer);
            setStatus('saving…', 'saving');
            timer = setTimeout(saveNow, 800);
        });
        function setStatus(msg, cls) {
            status.textContent = msg;
            status.className = 'status' + (cls ? ' ' + cls : '');
            if (cls === 'saved' || cls === 'cleared')
                setTimeout(() => { status.textContent = 'auto-saves as you type'; status.className = 'status'; }, 2500);
        }
        async function saveNow() {
            clearTimeout(timer);
            const res = await fetch('/save', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({prompt: ta.value}) });
            if (res.ok) setStatus('saved!', 'saved');
        }
        async function clearHistory() {
            if (!confirm('Clear all conversation history?')) return;
            await fetch('/clear', { method: 'POST' });
            setStatus('history cleared!', 'cleared');
        }
        let items = [];
        async function loadChecklist() { const res = await fetch('/checklist'); items = await res.json(); renderChecklist(); }
        function renderChecklist() {
            const el = document.getElementById('checklist');
            el.innerHTML = '';
            items.forEach((item, i) => {
                const div = document.createElement('div');
                div.className = 'check-item' + (item.done ? ' done' : '');
                div.innerHTML = `<input type="checkbox" ${item.done ? 'checked' : ''} onchange="toggle(${i})"><span onclick="toggle(${i})">${item.text}</span><button class="del" onclick="deleteItem(${i})">✕</button>`;
                el.appendChild(div);
            });
        }
        async function syncChecklist() { await fetch('/checklist', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(items) }); }
        function toggle(i) { items[i].done = !items[i].done; renderChecklist(); syncChecklist(); }
        function deleteItem(i) { items.splice(i, 1); renderChecklist(); syncChecklist(); }
        function addItem() {
            const input = document.getElementById('new-item');
            const text = input.value.trim();
            if (!text) return;
            items.push({ text, done: false });
            input.value = '';
            renderChecklist();
            syncChecklist();
        }
        loadChecklist();
    </script>
</body>
</html>"""


@app.route("/")
def index():
    prompt = read_personality().get("prompt", "")
    return PAGE.replace("PROMPT_PLACEHOLDER", prompt)

@app.route("/save", methods=["POST"])
def save():
    prompt = request.get_json().get("prompt", "")
    p = read_personality()
    p["prompt"] = prompt
    write_personality(p)
    return jsonify({"ok": True})

@app.route("/clear", methods=["POST"])
def clear_history():
    if os.path.exists(HISTORY_FILE):
        os.remove(HISTORY_FILE)
    log("[cyan]History cleared.[/]")
    return jsonify({"ok": True})

@app.route("/checklist")
def get_checklist():
    try:
        with open(CHECKLIST_FILE, encoding="utf-8") as f:
            return jsonify(json.load(f))
    except Exception:
        return jsonify([])

@app.route("/checklist", methods=["POST"])
def set_checklist():
    with open(CHECKLIST_FILE, "w", encoding="utf-8") as f:
        json.dump(request.get_json(), f)
    return jsonify({"ok": True})


# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    show_banner()
    threading.Thread(target=start_ngrok, daemon=True).start()
    threading.Thread(target=command_loop, daemon=True).start()
    app.run(host="0.0.0.0", port=5000)
