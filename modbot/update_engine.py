"""Updating the bot from a zip file: checking the zip, unpacking it safely, trying the new version, swapping the files in, and going back.

No Discord and no website in here, so all of it can be tested with plain files. How it fits together:

    stage_zip()     checks the zip and unpacks it into data/updates/staging/new (nothing in the bot's own folder is touched)
    run_update()    backs up the data, installs new libraries, starts the new version once on the side to see that it loads, then
                    swap_in() moves the old files to data/updates/previous and the new files into place
    undo()          the same swap the other way round
    update-guard.sh (run by start-bot.sh) puts the previous files back by itself if the new version fails to start three times in a row
    mark_good()     the new version calls this when it has been running well for a minute, which switches that guard off

What an update never touches: the .env file (token and settings), the data folder (database and backups) and the .venv folder (the
installed libraries)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import time
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

MAX_ZIP_BYTES = 60 * 1024 * 1024  # the size of the uploaded file
MAX_UNPACKED = 150 * 1024 * 1024  # all files together, once unpacked (a "zip bomb" is a small zip that unpacks to something enormous)
MAX_FILE = 40 * 1024 * 1024
MAX_FILES = 4000

# Names in the bot's folder that an update never replaces, and never takes from the zip.
PROTECTED = frozenset({".env", "data", ".venv", "venv", ".git", "__pycache__", ".pytest_cache", ".ruff_cache", "extras-install.log", "music-install.log"})
REQUIRED = ("main.py", "modbot/__init__.py", "modbot/bot.py", "requirements.txt", "start-bot.sh")
JUNK = ("__MACOSX/", ".DS_Store", "Thumbs.db", "desktop.ini")
TEXT_SCRIPTS = (".sh", ".service")  # these must have Linux line endings or bash can't read them

PIP_SECONDS = 900
PREFLIGHT_SECONDS = 240
KEEP_OUTPUT_LINES = 25

_VERSION = re.compile(r"""^__version__\s*=\s*["']([^"']+)["']""", re.MULTILINE)


class UpdateError(Exception):
    """Something stopped the update. The message is plain words for the person who asked."""


# --------------------------------------------------------------------------- versions


def read_version(text: str) -> str:
    found = _VERSION.search(text)
    return found.group(1).strip() if found else ""


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version))


def is_newer(new: str, current: str) -> bool:
    """True when `new` is a later version than `current`. A version nobody can read counts as not newer."""
    a, b = version_key(new), version_key(current)
    return bool(a) and a > b


def show_version(version: str) -> str:
    return f"v{version}" if version and version[0].isdigit() else (version or "unknown")


# --------------------------------------------------------------------------- the folders


def updates_dir(project: Path) -> Path:
    return project / "data" / "updates"


def staging_dir(updates: Path) -> Path:
    return updates / "staging"


@dataclass(slots=True)
class Bundle:
    """What was found in an uploaded zip."""

    version: str
    folder: str  # the folder inside the zip ("" when the files are at the top)
    files: int
    size: int  # bytes, unpacked
    items: list[str]  # the names in the bot's folder that will be replaced
    ignored: list[str]  # names in the zip that were left out on purpose
    uploaded_name: str = ""
    staged_at: float = field(default_factory=time.time)


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def load_staged(updates: Path) -> Bundle | None:
    """The zip that was uploaded and checked, if one is waiting."""
    try:
        data = json.loads((staging_dir(updates) / "info.json").read_text(encoding="utf-8"))
        if not (staging_dir(updates) / "new").is_dir():
            return None
        return Bundle(version=str(data["version"]), folder=str(data["folder"]), files=int(data["files"]), size=int(data["size"]),
                      items=[str(x) for x in data["items"]], ignored=[str(x) for x in data["ignored"]],
                      uploaded_name=str(data.get("uploaded_name", "")), staged_at=float(data.get("staged_at", 0)))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def discard_staged(updates: Path) -> None:
    shutil.rmtree(staging_dir(updates), ignore_errors=True)


def previous_info(updates: Path) -> dict | None:
    """What the last update replaced: {"version": "8", "replaced_by": "9", "at": 1700000000.0}, or None."""
    try:
        info = json.loads((updates / "previous.json").read_text(encoding="utf-8"))
        if (updates / "previous").is_dir() and isinstance(info, dict):
            return info
    except (OSError, ValueError):
        pass
    return None


# --------------------------------------------------------------------------- checking and unpacking the zip


def _clean_name(raw: str) -> str:
    name = raw.replace("\\", "/")
    parts = name.split("/")
    if name.startswith("/") or (len(parts[0]) == 2 and parts[0][1] == ":") or ".." in parts or "\x00" in name:
        raise UpdateError(f"The zip contains a file with an unsafe path ({raw[:80]!r}), so it was not opened. A real bot zip never does this.")
    return name


def _file_mode(info: zipfile.ZipInfo) -> int:
    return (info.external_attr >> 16) & 0o177777


def stage_zip(zip_path: Path, updates: Path, uploaded_name: str = "") -> Bundle:
    """Checks the zip and unpacks it into data/updates/staging/new. Raises UpdateError (with nothing left behind) if anything is wrong."""
    staging = staging_dir(updates)
    shutil.rmtree(staging, ignore_errors=True)
    try:
        return _stage(zip_path, updates, uploaded_name)
    except UpdateError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError):
        shutil.rmtree(staging, ignore_errors=True)
        raise UpdateError("That zip file is damaged, incomplete or made in a way I can't open. Download it again and try once more.") from None
    except OSError as error:
        shutil.rmtree(staging, ignore_errors=True)
        raise UpdateError(f"The zip could not be unpacked ({error.strerror or error}). Is the memory card full?") from None
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _stage(zip_path: Path, updates: Path, uploaded_name: str) -> Bundle:
    if not zipfile.is_zipfile(zip_path):
        raise UpdateError("That isn't a zip file. Choose the DiscordBot-v….zip file you were given, without unzipping it.")
    try:
        archive = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile:
        raise UpdateError("That zip file is damaged or incomplete. Download it again and try once more.") from None
    with archive:
        entries = []
        for info in archive.infolist():
            name = _clean_name(info.filename)
            if name.endswith("/") or any(name.startswith(j) or name.endswith("/" + j) or name == j for j in JUNK):
                continue
            kind = _file_mode(info) & 0o170000
            if kind not in (0, 0o100000):
                raise UpdateError(f"The zip contains something that isn't an ordinary file ({name[:80]!r}), so it was not opened.")
            if info.flag_bits & 0x1:
                raise UpdateError("This zip file is protected with a password. Use the plain zip file.")
            entries.append((name, info))
        if not entries:
            raise UpdateError("That zip file is empty.")
        if len(entries) > MAX_FILES:
            raise UpdateError(f"The zip holds {len(entries):,} files, far more than a bot update has. It was not opened.")
        if sum(info.file_size for _, info in entries) > MAX_UNPACKED or any(info.file_size > MAX_FILE for _, info in entries):
            raise UpdateError("The zip unpacks to something far bigger than a bot update. It was not opened.")

        all_names = {name for name, _ in entries}
        candidates = {name[: -len("modbot/__init__.py")] for name in all_names if name.endswith("modbot/__init__.py")}
        candidates = {root for root in candidates if root.count("/") <= 1 and (root == "" or root.endswith("/"))}
        roots = {root for root in candidates if root + "main.py" in all_names}
        if not roots and len(candidates) == 1:
            roots = candidates  # main.py is missing: said below, in plain words
        if not roots:
            raise UpdateError("That zip doesn't look like the bot: there is no modbot folder in it. Choose the DiscordBot-v….zip file.")
        if len(roots) > 1:
            raise UpdateError("That zip holds more than one copy of the bot, so I can't tell which to use.")
        root = roots.pop()
        names = {name[len(root):] for name, _ in entries if name.startswith(root)}
        missing = [needed for needed in REQUIRED if needed not in names]
        if missing:
            raise UpdateError("That zip is missing parts the bot needs (" + ", ".join(missing) + "), so it can't be a complete bot. Nothing was changed.")

        new = staging_dir(updates) / "new"
        new.mkdir(parents=True)
        new_root = new.resolve()
        ignored: set[str] = set()
        total = 0
        count = 0
        for name, info in entries:
            if not name.startswith(root):
                continue
            relative = name[len(root):]
            top = relative.split("/", 1)[0]
            parts = relative.split("/")
            if top in PROTECTED:
                ignored.add(top)
                continue
            if "__pycache__" in parts or relative.endswith((".pyc", ".pyo")):
                continue
            target = (new / relative).resolve()
            if new_root not in target.parents:
                raise UpdateError("The zip contains a file that would land outside its folder, so it was not opened.")
            target.parent.mkdir(parents=True, exist_ok=True)
            size = 0
            with archive.open(info) as source, open(target, "wb") as out:
                while chunk := source.read(1 << 16):
                    size += len(chunk)
                    total += len(chunk)
                    if size > MAX_FILE or total > MAX_UNPACKED:  # the sizes in the zip's header can lie, so count what really comes out
                        raise UpdateError("The zip unpacks to something far bigger than a bot update. It was not opened.")
                    out.write(chunk)
            if relative.endswith(TEXT_SCRIPTS):
                data = target.read_bytes()
                if b"\r\n" in data:
                    target.write_bytes(data.replace(b"\r\n", b"\n"))
            executable = bool(_file_mode(info) & 0o111) or relative.endswith(".sh")
            os.chmod(target, 0o755 if executable else 0o644)
            count += 1

        version = read_version((new / "modbot" / "__init__.py").read_text(encoding="utf-8", errors="replace"))
        bundle = Bundle(version=version, folder=root.rstrip("/"), files=count, size=total, items=sorted(os.listdir(new)),
                        ignored=sorted(ignored), uploaded_name=os.path.basename(uploaded_name.replace("\\", "/"))[:120])
    _write_json(staging_dir(updates) / "info.json", {"version": bundle.version, "folder": bundle.folder, "files": bundle.files, "size": bundle.size,
                                                        "items": bundle.items, "ignored": bundle.ignored, "uploaded_name": bundle.uploaded_name,
                                                        "staged_at": bundle.staged_at})
    return bundle


# --------------------------------------------------------------------------- swapping the files


def swap_in(project: Path, source: Path, updates: Path, *, from_version: str, to_version: str) -> list[str]:
    """Moves the files in `source` into the bot's folder. What they replace goes to data/updates/previous, so it can be put back.
    If anything goes wrong half-way, everything is put back as it was and OSError is raised."""
    previous = updates / "previous"
    shutil.rmtree(previous, ignore_errors=True)
    previous.mkdir(parents=True)
    names = sorted(name for name in os.listdir(source) if name not in PROTECTED)
    done: list[tuple[str, bool]] = []
    try:
        for name in names:
            target = project / name
            had = os.path.lexists(target)
            if had:
                os.rename(target, previous / name)
            done.append((name, had))
            os.rename(source / name, target)
    except OSError:
        for name, had in reversed(done):
            try:
                if not os.path.lexists(source / name) and os.path.lexists(project / name):
                    os.rename(project / name, source / name)
                if had and os.path.lexists(previous / name) and not os.path.lexists(project / name):
                    os.rename(previous / name, project / name)
            except OSError:
                pass
        raise
    _write_json(updates / "previous.json", {"version": from_version, "replaced_by": to_version, "at": time.time(), "names": names})
    (updates / "pending").write_text("0", encoding="utf-8")  # update-guard.sh counts the starts; mark_good() removes this
    return names


def undo(project: Path, updates: Path, *, current_version: str) -> list[str]:
    """Puts the files from before the last update back (and keeps the ones being replaced, so this can be undone as well)."""
    info = previous_info(updates)
    if info is None:
        raise UpdateError("There is no earlier version to go back to.")
    holding = updates / "restoring"
    shutil.rmtree(holding, ignore_errors=True)
    os.rename(updates / "previous", holding)
    try:
        names = swap_in(project, holding, updates, from_version=current_version, to_version=str(info.get("version", "")))
    except OSError:
        if not (updates / "previous").is_dir() or not any((updates / "previous").iterdir()):
            shutil.rmtree(updates / "previous", ignore_errors=True)
            os.rename(holding, updates / "previous")
        raise
    shutil.rmtree(holding, ignore_errors=True)
    return names


def mark_good(updates: Path) -> bool:
    """The new version has been running well: the guard no longer needs to watch it. True if there was something to switch off."""
    try:
        os.unlink(updates / "pending")
        return True
    except OSError:
        return False


def peek_rollback_note(updates: Path) -> str:
    try:
        return (updates / "rolled-back.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def take_rollback_note(updates: Path) -> str:
    """What update-guard.sh wrote when it had to put the old version back (read once, then removed)."""
    path = updates / "rolled-back.txt"
    try:
        text = path.read_text(encoding="utf-8").strip()
        path.unlink()
        return text
    except OSError:
        return ""


# --------------------------------------------------------------------------- trying the new version on the side

PREFLIGHT_CODE = r'''
import asyncio, os, sys
root = sys.argv[1]
sys.path.insert(0, root)
try:
    import modbot
    here = os.path.realpath(modbot.__file__)
    if not here.startswith(os.path.realpath(root)):
        raise RuntimeError("The check loaded the wrong copy of the bot: " + here)
    import modbot.config as settings
    settings.load_dotenv = lambda *args, **kwargs: False  # never read the real .env while trying things out
    from modbot.bot import ModBot

    async def main():
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: None)  # parts that wait for a Discord login complain when closed
        bot = ModBot(settings.Config.from_env())
        try:
            await bot.setup_hook()
            print("loaded", len(bot.extensions), "parts and", len(bot.tree.get_commands()), "commands")
        finally:
            await bot.close()

    asyncio.run(main())
except BaseException as error:
    import traceback
    traceback.print_exc()
    print("PREFLIGHT-FAILED: " + type(error).__name__ + ": " + str(error)[:400])
    raise SystemExit(1)
print("PREFLIGHT-OK", getattr(modbot, "__version__", "?"))
'''


async def run_process(command: list[str], *, cwd: Path, env: dict[str, str] | None, timeout: float) -> tuple[int, str]:
    """Runs a program and returns (exit code, everything it printed). A program that takes longer than `timeout` seconds is ended."""
    process = await asyncio.create_subprocess_exec(*command, cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL,
                                                   stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        return -1, f"It took longer than {int(timeout)} seconds and was stopped."
    return process.returncode or 0, output.decode("utf-8", errors="replace")


def tail(text: str, lines: int = KEEP_OUTPUT_LINES) -> str:
    kept = [line.rstrip() for line in text.strip().splitlines() if line.strip()]
    return "\n".join(kept[-lines:])


def _clean_environment() -> dict[str, str]:
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT", "PYTHONPATH") if key in os.environ}
    env.update({"DISCORD_TOKEN": "preflight-check-not-a-real-token", "DATABASE_PATH": ":memory:", "SYNC_COMMANDS": "false", "WEB_ENABLED": "false",
                "PYTHONUNBUFFERED": "1"})  # (compiled copies of the files are written on purpose: they move with the files, so the first start is quicker)
    return env


async def preflight(new_root: Path) -> str:
    """Starts the new version once, on its own, with an empty throw-away database and no Discord, to see that it loads. Returns what it said."""
    code, output = await run_process([sys.executable, "-c", PREFLIGHT_CODE, str(new_root)], cwd=new_root, env=_clean_environment(), timeout=PREFLIGHT_SECONDS)
    if code != 0 or "PREFLIGHT-OK" not in output:
        raise UpdateError("The new version did not load when I tried it, so nothing was changed. " + _first_cause(output))
    return "\n".join(line for line in output.splitlines() if line.startswith(("loaded", "PREFLIGHT-OK")))


def _first_cause(output: str) -> str:
    lines = [line.strip() for line in output.strip().splitlines() if line.strip()]
    for line in lines:
        if line.startswith("PREFLIGHT-FAILED: "):
            return "It said: " + line[len("PREFLIGHT-FAILED: "):][:400]
    return ("It said: " + lines[-1][:300]) if lines else ""


async def install_libraries(project: Path, new_root: Path) -> str:
    """Installs the libraries the new version needs, when its requirements.txt differs from what start-bot.sh installed last. Returns a note."""
    wanted = new_root / "requirements.txt"
    installed = project / ".venv" / "requirements.installed"
    try:
        if installed.read_bytes() == wanted.read_bytes():
            return "No new libraries are needed."
    except OSError:
        pass
    code, output = await run_process([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-r", str(wanted)], cwd=project,
                                     env=None, timeout=PIP_SECONDS)
    if code != 0:
        raise UpdateError("The libraries the new version needs could not be installed (is the Pi connected to the internet?), so nothing was changed. "
                          + _first_cause(output))
    try:  # so that start-bot.sh does not install them a second time
        installed.write_bytes(wanted.read_bytes())
    except OSError:
        pass
    return "Installed the libraries the new version needs."


# --------------------------------------------------------------------------- the whole update, step by step


@dataclass
class Step:
    label: str
    state: str = "wait"  # wait, run, ok, skip or fail
    note: str = ""


@dataclass
class Job:
    """One update (or undo) in progress. The progress page shows it."""

    kind: str  # "update" or "undo"
    steps: list[Step]
    from_version: str = ""
    to_version: str = ""
    error: str = ""
    detail: str = ""
    swapped: bool = False
    restarting: bool = False
    finished: bool = False
    started: float = field(default_factory=time.time)

    @property
    def running(self) -> bool:
        return not self.finished and not self.error

    def begin(self, index: int) -> None:
        self.steps[index].state = "run"

    def done(self, index: int, note: str = "", state: str = "ok") -> None:
        self.steps[index].state, self.steps[index].note = state, note

    def fail(self, index: int, message: str, detail: str = "") -> None:
        self.steps[index].state = "fail"
        self.error, self.detail = message, detail


UPDATE_STEPS = ("Back up your data", "Install new libraries, if the update needs any", "Try the new version on the side (to see that it starts)",
                "Swap in the new files", "Restart the bot")
UNDO_STEPS = ("Back up your data", "Put the earlier files back", "Restart the bot")


def new_update_job(from_version: str, to_version: str) -> Job:
    return Job("update", [Step(label) for label in UPDATE_STEPS], from_version, to_version)


def new_undo_job(from_version: str, to_version: str) -> Job:
    return Job("undo", [Step(label) for label in UNDO_STEPS], from_version, to_version)


Backup = Callable[[], Awaitable[str]]


async def _backup_step(job: Job, backup: Backup) -> None:
    job.begin(0)
    try:
        job.done(0, await backup())
    except UpdateError as error:
        job.fail(0, f"The backup of your data didn't work, so nothing was changed. {error}")
        raise


async def run_update(job: Job, *, project: Path, updates: Path, backup: Backup,
                     installer=install_libraries, checker=preflight) -> None:
    """Runs the steps of an update up to and including the swap. On any problem the job says what went wrong and nothing has been changed.
    The restart (the last step) is the caller's job."""
    try:
        bundle = load_staged(updates)
        if bundle is None:
            job.error = "The zip that was uploaded is gone. Upload it again."
            return
        new_root = staging_dir(updates) / "new"
        await _backup_step(job, backup)
        job.begin(1)
        try:
            job.done(1, await installer(project, new_root))
        except UpdateError as error:
            job.fail(1, str(error))
            return
        job.begin(2)
        try:
            job.done(2, await checker(new_root))
        except UpdateError as error:
            job.fail(2, str(error))
            return
        job.begin(3)
        try:
            names = await asyncio.to_thread(swap_in, project, new_root, updates, from_version=job.from_version, to_version=bundle.version)
        except OSError as error:
            job.fail(3, f"The files could not be swapped ({error.strerror or error}). Everything was put back as it was.")
            return
        discard_staged(updates)
        job.done(3, f"Replaced {len(names)} items. The earlier version is kept, so this can be undone.")
        job.swapped = True
    except UpdateError:
        return  # the step that raised it has already put the message in the job
    except Exception as error:  # something unexpected: say so, and the log has the story
        job.error = f"Something unexpected went wrong ({type(error).__name__}), so the update was stopped. The Log page has the details."
        raise
    finally:
        job.finished = job.finished or bool(job.error) or job.swapped


async def run_undo(job: Job, *, project: Path, updates: Path, backup: Backup) -> None:
    try:
        await _backup_step(job, backup)
        job.begin(1)
        try:
            names = await asyncio.to_thread(undo, project, updates, current_version=job.from_version)
        except (OSError, UpdateError) as error:
            job.fail(1, f"The earlier files could not be put back ({getattr(error, 'strerror', None) or error}). Nothing was changed.")
            return
        job.done(1, f"Put back {len(names)} items.")
        job.swapped = True
    except UpdateError:
        return
    except Exception as error:
        job.error = f"Something unexpected went wrong ({type(error).__name__}). The Log page has the details."
        raise
    finally:
        job.finished = job.finished or bool(job.error) or job.swapped
