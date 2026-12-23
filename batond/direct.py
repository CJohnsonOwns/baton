"""Hands that need no mouse: files, the clipboard and commands you have approved.

Clicking through a save dialog to write three lines is like walking round the house to post a letter to the next
room. These go straight there. They stay inside your own folders, never open anything that looks like a key or a
password, never touch Baton's own settings, and what they change can be taken back ("undo what you just did").
"""
from __future__ import annotations

import fnmatch
import logging
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Optional

from rapidfuzz import fuzz

from . import jobs
from .mask import GONE, mask
from .undo import Ledger

log = logging.getLogger("baton.direct")
ROOT = Path(__file__).resolve().parent.parent
MOST = 20_000_000           # a text file bigger than this is not for reading
# Never opened, listed or written, wherever they are.
PRIVATE = re.compile(r"^(?:\.env.*|.*\.(?:pem|pfx|p12|ppk|kdbx?|jks|keystore|asc|gpg|ovpn)|.*\.key|id_(?:rsa|dsa|ecdsa|ed25519).*|\.?netrc|\.?git-credentials|\.npmrc|\.pypirc|"
                     r"(?:.*[ _.-])?(?:credentials?|secrets?|passwords?|passwd|tokens?|cookies|api[ _-]?keys?|recovery[ _-]?codes?|seed[ _-]?phrase)(?:[ _.-].*)?)$", re.I)
# Things that run, or that tell other programs and agents what to do. They can be read, not written.
RUNS = re.compile(r"^(?:.*\.(?:exe|dll|com|scr|msi|msix|reg|lnk|url|bat|cmd|ps1|psm1|psd1|vbs|vbe|wsf|hta|cpl|sys|jar)|desktop\.ini|autorun\.inf|claude\.md|agents\.md|gemini\.md|\.mcp\.json)$", re.I)
NOT_THERE = {"appdata", "powershell", "windowspowershell", "node_modules", "$recycle.bin", "system volume information"}
HOMES = ("Documents", "Desktop", "Downloads", "Pictures", "Music", "Videos")


class No(Exception):
    """Refused, with the reason in words."""


def own_folders(extra: Any = ()) -> list[Path]:
    """The folders that are plainly yours: the usual ones, anything else you made in your home folder, and what
    config.toml adds."""
    from .work import documents
    home = Path.home()
    rows = [documents(), *(home / n for n in HOMES)]
    try:
        rows += [p for p in home.iterdir() if p.is_dir() and not p.name.startswith((".", "$", "_")) and p.name.lower() not in NOT_THERE and not p.is_symlink()
                 and not p.is_junction()]           # (Windows keeps old names such as "Local Settings" there, and they lead straight into AppData)
    except OSError:
        pass
    rows += [Path(os.path.expandvars(str(x))).expanduser() for x in extra or ()]
    out: list[Path] = []
    for p in rows:
        try:
            p = p.resolve()
        except OSError:
            continue
        if p.is_dir() and p not in out and not any(x.lower() in NOT_THERE for x in p.parts):
            out.append(p)
    return out


def _size(n: int) -> str:
    return f"{n} bytes" if n < 1024 else f"{n / 1024:.0f} KB" if n < 1024 ** 2 else f"{n / 1024 ** 2:.1f} MB"


def decode(raw: bytes) -> tuple[str, str]:
    """The text, and how it was written, so it goes back the same way."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16"), "utf-16"
    if b"\0" in raw[:8000]:
        raise No("that is not a text file")
    if raw[:3] == b"\xef\xbb\xbf":
        return raw.decode("utf-8-sig"), "utf-8-sig"
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace"), "cp1252"


class Files:
    """One caller's way into the file system. `roots` is all it can reach."""

    def __init__(self, roots: list[Path], ledger: Optional[Ledger] = None, group: Callable[[], str] = lambda: "files", on_change: Callable[[str], None] = lambda p: None):
        self.roots, self.ledger, self.group, self.on_change = [r.resolve() for r in roots], ledger, group, on_change

    # -- where it may go ----------------------------------------------------------------------------
    def place(self, path: str, write: bool = False) -> Path:
        given = os.path.expandvars(str(path or "").strip().strip('"'))
        if not given:
            raise No("no path was given")
        p = Path(given).expanduser()
        if not p.is_absolute():
            if len(self.roots) > 1 and p.parts and p.parts[0].lower() in [n.lower() for n in HOMES]:
                p = next((r for r in self.roots if r.name.lower() == p.parts[0].lower()), Path.home() / p.parts[0]).joinpath(*p.parts[1:])
            else:
                p = self.roots[0] / p
        p = p.resolve()                             # (follows links, so a shortcut can't lead out)
        if not any(p == r or r in p.parents for r in self.roots):
            raise No(f"{p} is outside the folders this may use ({', '.join(str(r) for r in self.roots[:7])})")
        inside = next(r for r in self.roots if p == r or r in p.parents)
        rest = p.relative_to(inside).parts
        if any(x.lower() in NOT_THERE or x.startswith(".") and x not in (".", "..") for x in rest[:-1]) or any(PRIVATE.match(x) for x in rest):
            raise No(f"{p.name} is private (keys, passwords or a program's own files), so it stays closed")
        if ":" in "".join(rest):
            raise No("that is not an ordinary file name")
        if write and (p == ROOT or ROOT in p.parents):
            raise No("Baton's own files can't be changed this way")
        if write and (RUNS.match(p.name) or rest and rest[-1].startswith(".")):
            raise No(f"{p.name} is something that runs or steers other programs; it can be read but not written")
        return p

    def _bytes(self, p: Path) -> bytes:
        if p.is_dir():
            raise No(f"{p} is a folder")
        if not p.exists():
            near = ", ".join(x.name for x in sorted(p.parent.iterdir(), key=lambda x: -fuzz.ratio(x.name.lower(), p.name.lower()))[:4] if not PRIVATE.match(x.name)) if p.parent.is_dir() else ""
            raise No(f"{p} does not exist" + (f". Nearby: {near}" if near else ""))
        if p.stat().st_size > MOST:
            raise No(f"{p.name} is too big to read as text ({_size(p.stat().st_size)})")
        return p.read_bytes()

    def _note(self, what: str, back: Optional[Callable[[], Any]] = None, why: str = "") -> None:
        if self.ledger is not None:
            self.ledger.add(self.group(), what, call=back, why=why)

    # -- reading ---------------------------------------------------------------------------------------
    def read(self, path: str, start: int = 0, length: int = 12000) -> str:
        p = self.place(path)
        text, _ = decode(self._bytes(p))
        a = max(0, start if start >= 0 else len(text) + start)
        part = text[a:a + max(1, min(length, 60_000))]
        more = f"; go on with start={a + len(part)}" if a + len(part) < len(text) else ""
        return mask(f"{p}, characters {a} to {a + len(part)} of {len(text)}{more}:\n{part}")

    def _walk(self, top: Path, deep: bool):
        """Every ordinary file and folder below `top`, private corners left out."""
        todo, seen = [top], 0
        while todo:
            try:
                rows = sorted(os.scandir(todo.pop(0)), key=lambda e: e.name.lower())
            except OSError:
                continue
            for e in rows:
                seen += 1
                if seen > 60_000:
                    return
                if e.name.startswith((".", "$")) or e.name.lower() in NOT_THERE or PRIVATE.match(e.name):
                    continue
                folder = e.is_dir(follow_symlinks=False)
                if deep and folder and not e.is_junction():
                    todo.append(Path(e.path))
                yield e, folder

    def list(self, path: str = "", pattern: str = "*", deep: bool = False, most: int = 200) -> str:
        if not path and len(self.roots) > 1:
            return "folders this may use:\n" + "\n".join(str(r) for r in self.roots)
        top = self.place(path or ".")
        if not top.is_dir():
            raise No(f"{top} is not a folder")
        rows, n = [], 0
        for e, folder in self._walk(top, deep):
            if not fnmatch.fnmatch(e.name.lower(), pattern.lower()):
                continue
            n += 1
            if len(rows) < most:
                st = e.stat(follow_symlinks=False)
                name = str(Path(e.path).relative_to(top))
                rows.append(f"{name}\\" if folder else f"{name}  {_size(st.st_size)}  {time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime))}")
        return mask(f"{top}: {n} item(s)" + (f", the first {most}" if n > most else "") + ("\n" + "\n".join(rows) if rows else ""))

    def find(self, path: str, text: str, pattern: str = "*") -> str:
        """Files below a folder with these words in them, and the line each time."""
        if not text.strip():
            raise No("give the words to look for as `text`")
        top, low, out, looked = self.place(path or "."), text.lower(), [], 0
        end = time.monotonic() + 20
        for e, folder in self._walk(top, True) if top.is_dir() else ():
            if folder or not fnmatch.fnmatch(e.name.lower(), pattern.lower()):
                continue
            if len(out) >= 60 or time.monotonic() > end:
                out.append("(there may be more)")
                break
            if low in e.name.lower():
                out.append(f"{e.path}: in its name")
            if e.stat(follow_symlinks=False).st_size > 2_000_000:
                continue
            try:
                body, _ = decode(Path(e.path).read_bytes())
            except (No, OSError):
                continue
            looked += 1
            hits = [(i, line.strip()) for i, line in enumerate(body.splitlines(), 1) if low in line.lower()]
            out += [f"{e.path}:{i}: {line[:180]}" for i, line in hits[:3]] + ([f"  and {len(hits) - 3} more in this one"] if len(hits) > 3 else [])
        return mask(f'"{text}" in {top} ({looked} text files read):\n' + ("\n".join(out) or "nowhere"))

    # -- changing ----------------------------------------------------------------------------------------
    def _put(self, p: Path, text: str, how: str) -> str:
        was = self._bytes(p) if p.exists() else None
        enc, crlf = "utf-8", os.linesep == "\r\n" and p.suffix.lower() == ".txt"
        if was is not None:
            old, enc = decode(was)
            crlf = "\r\n" in old if "\n" in old else crlf
            if GONE in text and GONE not in old:
                raise No(f"the new text has {GONE} in it, which stands for something you were not shown; writing it would lose the real thing. Use action \"replace\" for just the part that changes")
        text = text.replace("\r\n", "\n")
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".baton-tmp")
        new = (text.replace("\n", "\r\n") if crlf else text).encode(enc, "replace" if enc == "cp1252" else "strict")
        try:
            tmp.write_bytes(new)
            os.replace(tmp, p)
        finally:
            tmp.unlink(missing_ok=True)

        def back():
            if p.exists() and p.read_bytes() != new:        # (by what is in it: several changes are undone one after the other)
                raise RuntimeError("it has been changed again since")
            p.unlink(missing_ok=True) if was is None else p.write_bytes(was)
        self._note(f"{how} {p.name}", back)
        self.on_change(str(p))
        log.info("file: %s %s (%d characters)", how.lower(), p.suffix or "a file", len(text))
        return f"{how} {p} ({len(text)} characters)."

    def write(self, path: str, text: str) -> str:
        p = self.place(path, True)
        return self._put(p, text, "Rewrote" if p.exists() else "Wrote")

    def append(self, path: str, text: str) -> str:
        p = self.place(path, True)
        old = decode(self._bytes(p))[0].replace("\r\n", "\n") if p.exists() else ""
        return self._put(p, old + ("\n" if old and not old.endswith("\n") and not text.startswith("\n") else "") + text, "Added to" if old else "Wrote")

    def replace(self, path: str, find: str, text: str) -> str:
        p = self.place(path, True)
        old = decode(self._bytes(p))[0].replace("\r\n", "\n")
        find = find.replace("\r\n", "\n")
        n = old.count(find) if find else 0
        if n != 1:
            raise No(f"the words to replace are in {p.name} {n} times; give a piece that is there exactly once")
        return self._put(p, old.replace(find, text), "Changed")

    def move(self, pairs: list, copy: bool = False) -> str:
        """One or many. Nothing is ever overwritten."""
        done, bad = [], []
        for pair in pairs[:500]:
            try:
                a, b = (pair["from"], pair["to"]) if isinstance(pair, dict) else pair
                src, dst = self.place(a, not copy), self.place(b, True)
                if not src.exists():
                    raise No(f"{src} does not exist")
                if src in self.roots:
                    raise No(f"{src} itself stays where it is")
                if dst.is_dir() or str(b).endswith(("\\", "/")):
                    dst = self.place(str(dst / src.name), True)
                if dst.exists():
                    raise No(f"{dst} is already there")
                dst.parent.mkdir(parents=True, exist_ok=True)
                if copy:
                    shutil.copytree(src, dst) if src.is_dir() else shutil.copy2(src, dst)
                else:
                    shutil.move(str(src), str(dst))
                done.append((src, dst))
                self.on_change(str(dst))
            except No as e:
                bad.append(str(e))
            except (OSError, ValueError, KeyError, TypeError) as e:
                bad.append(f"{pair}: {e}"[:200])

        def back():
            for src, dst in reversed(done):
                if copy:
                    _bin(dst)
                elif dst.exists() and not src.exists():
                    src.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(dst), str(src))
                try:
                    dst.parent.rmdir()              # a folder made for it, if it is empty again
                except OSError:
                    pass
        verb = "Copied" if copy else "Moved"
        if done:
            self._note(f"{verb} {done[0][0].name if len(done) == 1 else f'{len(done)} files'}", back)
        return f"{verb} {len(done)} of {len(pairs)}." + (f" {verb}: {done[0][0]} -> {done[0][1]}" if len(done) == 1 else "") + ("\nNot done:\n" + "\n".join(bad[:20]) if bad else "")

    def folder(self, path: str) -> str:
        p = self.place(path, True)
        if p.is_dir():
            return f"{p} is already there."
        p.mkdir(parents=True)
        self._note(f"Made the folder {p.name}", p.rmdir)
        return f"Made {p}."

    def delete(self, paths: list) -> str:
        gone = []
        for x in paths[:200]:
            p = self.place(x, True)
            if p in self.roots or p.parent == p:
                raise No(f"{p} itself can't be deleted")
            if not p.exists():
                raise No(f"{p} does not exist" + (f" ({len(gone)} before it are in the Recycle Bin)" if gone else ""))
            _bin(p)
            gone.append(p)
        self._note(f"Deleted {gone[0].name if len(gone) == 1 else f'{len(gone)} files'}", why="it is in the Recycle Bin, and can be restored from there")
        return f"Moved {len(gone)} to the Recycle Bin."


def _bin(p: Path) -> None:
    """To the Recycle Bin, never for good."""
    from win32com.shell import shell, shellcon
    code, aborted = shell.SHFileOperation((0, shellcon.FO_DELETE, str(p), None,
                                           shellcon.FOF_ALLOWUNDO | shellcon.FOF_NOCONFIRMATION | shellcon.FOF_SILENT | shellcon.FOF_NOERRORUI | 0x4000, None, None))
    if code or aborted or p.exists():
        raise OSError(f"Windows would not move {p.name} to the Recycle Bin")


# ---- the clipboard ----------------------------------------------------------------------------------------

def clip_get() -> Optional[str]:
    """What was copied last, as text. None if it isn't text. Raises No if a password manager marked it as private."""
    import win32clipboard as c
    for _ in range(10):
        try:
            c.OpenClipboard()
            break
        except Exception:
            time.sleep(0.03)
    else:
        raise No("another program is using the clipboard")
    try:
        for name in ("ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore"):
            if c.IsClipboardFormatAvailable(c.RegisterClipboardFormat(name)):
                raise No("what is on the clipboard was marked as private by the program it came from")
        fmt = c.RegisterClipboardFormat("CanIncludeInClipboardHistory")
        if c.IsClipboardFormatAvailable(fmt) and not any(c.GetClipboardData(fmt)):
            raise No("what is on the clipboard was marked as private by the program it came from")
        return c.GetClipboardData(c.CF_UNICODETEXT) if c.IsClipboardFormatAvailable(c.CF_UNICODETEXT) else None
    finally:
        c.CloseClipboard()


def clip_set(text: str) -> None:
    import win32clipboard as c
    for _ in range(10):
        try:
            c.OpenClipboard()
            break
        except Exception:
            time.sleep(0.03)
    else:
        raise No("another program is using the clipboard")
    try:
        c.EmptyClipboard()
        c.SetClipboardText(text, c.CF_UNICODETEXT)
    finally:
        c.CloseClipboard()


# ---- commands you have approved ------------------------------------------------------------------------------

class Commands:
    """Only what is written in config.toml under [commands], word for word: a name, and what it runs. No shell, and
    nothing can be added to it from outside."""

    def __init__(self, table: Optional[dict]):
        self.rows = {str(k): v for k, v in (table or {}).items()}

    def names(self) -> str:
        return ", ".join(self.rows) or "none yet (they are approved by writing them in config.toml under [commands])"

    def run(self, name: str, limit: float = 60.0) -> str:
        hit = max(self.rows, key=lambda k: fuzz.ratio(name.lower(), k.lower()), default=None)
        if hit is None or fuzz.ratio(name.lower(), hit.lower()) < 80:
            raise No(f"no approved command is called {name!r}. Approved: {self.names()}")
        line = self.rows[hit]
        args = [str(x) for x in line] if isinstance(line, list) else [a.strip('"') for a in shlex.split(str(line), posix=False)]
        args[0] = shutil.which(args[0]) or args[0]
        log.info("approved command: %s", hit)
        try:
            proc = jobs.spawn(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", cwd=str(Path.home()))
        except OSError as e:
            raise No(f"{hit} could not be started: {e}")
        try:
            out, _ = proc.communicate(timeout=limit)
        except subprocess.TimeoutExpired:
            jobs.end(proc)
            raise No(f"{hit} was still running after {limit:.0f} seconds, so it was ended")
        return mask(f"{hit}: finished with code {proc.returncode}.\n{out.strip()[-5000:]}")
