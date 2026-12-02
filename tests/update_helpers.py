"""Small zip files and fake bot folders for the update tests."""

import io
import zipfile
from pathlib import Path

OLD = {"main.py": "print('old')\n", "modbot/__init__.py": '__version__ = "9"\n', "modbot/bot.py": "OLD = True\n", "requirements.txt": "discord.py\n",
       "start-bot.sh": "#!/usr/bin/env bash\necho old\n", "README.md": "old readme\n", "extra.txt": "only in the old folder\n"}


def new_files(version="10"):
    return {"main.py": "print('new')\n", "modbot/__init__.py": f'__version__ = "{version}"\n', "modbot/bot.py": "NEW = True\n",
            "requirements.txt": "discord.py\n", "start-bot.sh": "#!/usr/bin/env bash\r\necho new\r\n", "README.md": "new readme\n",
            ".env": "DISCORD_TOKEN=secret-from-the-zip\n", "data/modbot.db": "database from the zip", "modbot/__pycache__/bot.cpython-313.pyc": "junk"}


def make_zip(files=None, root="discord-mod-bot-v10", extra=(), version="10", compression=zipfile.ZIP_DEFLATED) -> bytes:
    """A bot zip as bytes. `extra` is a list of (ZipInfo or name, data) added as they are, for the odd cases."""
    files = new_files(version) if files is None else files
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as archive:
        for name, data in files.items():
            info = zipfile.ZipInfo((root + "/" if root else "") + name)
            info.external_attr = (0o755 if name.endswith(".sh") else 0o644) << 16
            archive.writestr(info, data)
        for item, data in extra:
            archive.writestr(item, data)
    return buffer.getvalue()


def write_zip(path: Path, **kwargs) -> Path:
    path.write_bytes(make_zip(**kwargs))
    return path


def make_project(folder: Path) -> Path:
    """A pretend installed bot: old code, plus the things an update must never touch."""
    for name, text in OLD.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)
    (folder / ".env").write_text("DISCORD_TOKEN=my-own-token\n")
    (folder / "data").mkdir(exist_ok=True)
    (folder / "data" / "modbot.db").write_text("my database")
    (folder / ".venv").mkdir(exist_ok=True)
    (folder / ".venv" / "keep.txt").write_text("libraries")
    return folder


def snapshot(folder: Path) -> dict:
    """Every file in a folder and what it holds, to compare before and after."""
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}
