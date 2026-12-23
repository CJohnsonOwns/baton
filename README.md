# Baton

Baton lets you use a Windows PC by talking, and lets an AI use your mouse and keyboard while you watch. What it is about to do
is drawn on your screen as a checklist and played one step at a time. Touch the mouse and it pauses. Say "stop" and it stops.

![Baton paints a sunset in Paint, then paints it again the way Van Gogh would](docs/demo.gif)

[Get the one-minute film, with sound](https://github.com/CJohnsonOwns/baton/releases/latest/download/baton-demo.mp4). Every run in
it is real, on a fresh Windows 11 PC, with Claude Opus 5.6 in Claude Code doing the thinking. Where the film is sped up, the
clock in the corner shows how long it really took. The voices are computer-made.

- Many commands need no AI at all: open and move windows, click things by name, scroll, dictate, search, timers, volume.
- For the rest you connect an AI: a Claude Code or Codex session you have open, or one that Baton asks by itself through an API
  key, your ChatGPT plan, or a model on your own PC.
- Your voice is turned into words on your own PC.

Baton is free software under GPL-3.0. It is not made or endorsed by Anthropic, OpenAI, NVIDIA or Microsoft.

This is one person's hobby project, by [@BTCBuilds](https://x.com/BTCBuilds). Bug reports are welcome; there is no promise of an
answer, or that other people's code gets taken in. Make it your own if you like: that is what the licence is for.

## What you can ask for

| | |
| --- | --- |
| ![An expense form, filled in, waiting for a go](docs/asks-first.jpg) | ![A page made bigger, with one paragraph marked](docs/small-print.jpg) |
| "Fill in this expense form from the invoice, and send it." It fills in the form, then waits for your "go" before it sends. | "These words are too small for me. Make them bigger, and find what I need to bring." |
| ![A ring around the thing to click next](docs/show-me.jpg) | ![A painting with a haiku next to it](docs/haiku.jpg) |
| "Show me how to change my wallpaper. I want to click it myself." It points, you click. | "Open Notepad next to it, and write a haiku about the painting." |

Also: "Tidy up my downloads folder", and "undo" to put every file back. Or, without any AI: "Set a timer for ten minutes for the
pasta."

## What it needs

- Windows 11 (Windows 10 is untested), a microphone for the voice part, and English: the speech models know no other language.
- [Python 3.12](https://www.python.org/downloads/) and [Node.js](https://nodejs.org/) 22.12 or newer.
- About 1 GB of memory while it runs, and 2 GB of disk. No graphics card is needed.

## Install

In PowerShell, in the folder where you want it:

```powershell
git clone https://github.com/CJohnsonOwns/baton.git
cd baton
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt -r voice\requirements.txt
.venv\Scripts\python -m voice.weights
npm install --prefix overlay
```

`voice.weights` fetches two speech models (about 730 MB) and checks them. If you have an NVIDIA card with 2 GB to spare,
`requirements-nvidia.txt` explains how to add a larger one that hears a little better. Baton works well without it.

## Start and stop

```powershell
.\start-baton.ps1
.\stop-baton.ps1
```

If Windows says that running scripts is disabled, use `powershell -ExecutionPolicy Bypass -File start-baton.ps1`.

Run it as yourself, not as administrator. It then can't control programs that do run as administrator, and that is on purpose.

Tap Right Ctrl to turn the microphone on, tap again to turn it off, or hold it while you talk. Or say "Hey computer" after a
short pause, and go straight on: "Hey computer, what can I say?" shows what works without an AI.

The talk key, the wake phrase and everything else are in `config.toml`, with a line of explanation each. Restart Baton after
a change.

## Connect an AI

There are two ways, and you can have both. A session that is listening goes first.

### A session you have open: Claude Code or Codex

This works with a Claude or ChatGPT plan, because it is your own session that does the work. Tell it once where Baton is:

```powershell
claude mcp add --transport http --scope user baton http://127.0.0.1:8377/mcp
codex mcp add baton --url http://127.0.0.1:8377/mcp
```

Codex ends a tool call after a minute, so it would ask Baton for news every minute. To give it more time, add one line to
`.codex\config.toml` in your user folder, below `[mcp_servers.baton]`:

```toml
tool_timeout_sec = 300
```

With Baton running, open a session and ask it for something on your screen. To talk to it, write:

> Listen for what I say through Baton, do it, and keep listening. (In Codex, after the change above: with wait_seconds 280.)

From then on, what you say goes to that session. It may ask for permission the first time it uses one of Baton's tools: allow
them, or it waits for you in its own window. Close the session and Baton says "No session is listening". It keeps what you
said for the next one.

Baton never starts Claude Code or Codex and does not touch their sign-ins.

### An AI that Baton asks by itself

It answers when no session is listening, and it also does background jobs and errands. In Baton's folder:

```powershell
.\connect.ps1 anthropic      # with an API key from Anthropic
.\connect.ps1 openai         # with an API key from OpenAI
.\connect.ps1 chatgpt        # with your ChatGPT plan (Plus or Pro): you sign in at OpenAI, in your browser
.\connect.ps1 local http://127.0.0.1:11434/v1 NAME      # with a model on your own PC
.\connect.ps1 check          # asks it one small thing
.\connect.ps1                # shows what is connected
```

Restart Baton afterwards. An API key is paid for by use, at the prices of its maker; set a spending limit there. A ChatGPT plan
has its own limits, and Baton only works in the background with it if you say yes to that separately. A Claude plan can't be
used this way, only through a session. A model on your PC has to understand OpenAI's Responses API and tools, and pictures if
it is to look at any.

Which models are used is in `config.toml` under `[brain]`.

## What leaves your PC

- Your voice: never. Recognition runs offline, and no sound is saved.
- The AI you connect gets your words and, for what you ask, the text of the window in front, sometimes a picture of a window.
  That goes to its maker under your account there. If you connect none, or one on this PC, nothing leaves.
- Background jobs that look something up use that maker's own web search. They can't read your files, and jobs that can read
  your files can't go online.
- Your key or sign-in is kept in Windows' Credential Manager and sent only to its maker. `.\connect.ps1 disconnect NAME`
  removes it: do that before you delete Baton's folder.
- Things that look like keys and passwords are blacked out before text goes to a model or into the log. That catches common
  shapes, not everything. Don't have secrets on screen while an AI works.
- Baton has no servers, no accounts and no statistics. Its own notes (what you asked, what worked, layouts, timers) are plain
  files in `data`, and the log is in `logs`. Delete them whenever you like.

## Known limits

- An AI can misread a screen. Before it sends, deletes or pays, Baton waits for your "go" (`confirm_irreversible`). It
  recognises such buttons by their words, so it can miss one. Watch it, above all with things you can't undo.
- Any program that runs under your Windows account can reach Baton's address on this PC, as it could move your mouse itself.
- It reads windows through Windows' accessibility interface. Games, remote desktops and some drawing programs show it little
  or nothing; there it has to go by pictures, which is slower and less exact.
- A video or another person saying the wake phrase wakes it too. In a noisy room it can miss you; the talk key always works.
- One request at a time has the mouse. Others wait their turn.

## For developers

`AGENTS.md` has the map of the code, how to run the tests, and the few rules that matter. `THIRD_PARTY.md` lists whose work
Baton builds on.
