@echo off
setlocal EnableExtensions
title The One and Only Bot
cd /d "%~dp0"

echo ================================================
echo    The One and Only Bot
echo ================================================
echo.

rem ---- 1. Find Python 3.10 or newer. Python 3.13 is preferred: the very newest versions often have no ready-made music add-ons yet.
set "PY="
where py >nul 2>nul
if errorlevel 1 goto :nolauncher
for %%V in (3.13 3.12 3.14 3.11 3.10) do call :trypython %%V
if not defined PY set "PY=py -3"
:nolauncher
if not defined PY (
    where python >nul 2>nul
    if not errorlevel 1 set "PY=python"
)
if not defined PY goto :nopython
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 goto :nopython
set "NEWPY="
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 15) else 1)" >nul 2>nul
if not errorlevel 1 set "NEWPY=1"

rem ---- 2. The settings file with the bot token ------------------------
if not exist ".env" goto :noenv

rem ---- 3. A private Python environment. It is made again when the Python version changes.
%PY% --version > "%TEMP%\modbot-python.txt" 2>&1
if not exist ".venv\Scripts\python.exe" goto :makeenv
fc /b "%TEMP%\modbot-python.txt" ".venv\made-with.txt" >nul 2>nul
if not errorlevel 1 goto :haveenv
echo Setting things up again with the best Python found. This takes a few minutes...
rmdir /s /q .venv
:makeenv
if exist ".venv\Scripts\python.exe" goto :haveenv
echo First run: setting things up. This takes a minute or two...
%PY% -m venv .venv
if errorlevel 1 goto :fail
copy /y "%TEMP%\modbot-python.txt" ".venv\made-with.txt" >nul
:haveenv
set "VPY=.venv\Scripts\python.exe"

rem ---- 4. Install the libraries (again only if requirements.txt changed)
fc /b requirements.txt .venv\requirements.installed >nul 2>nul
if not errorlevel 1 goto :extras
echo Installing the libraries the bot needs...
"%VPY%" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto :fail
copy /y requirements.txt .venv\requirements.installed >nul

:extras
rem ---- 4b. The picture library (Pillow) that draws the /profile cards. Optional: without it /profile shows a text card instead.
if not exist requirements-extras.txt goto :music
"%VPY%" -c "import PIL" >nul 2>nul
if not errorlevel 1 goto :music
if exist .venv\extras.failed goto :music
echo Installing the picture library for the profile cards...
if exist extras-install.log del extras-install.log
"%VPY%" -m pip install --disable-pip-version-check -q -r requirements-extras.txt >> extras-install.log 2>&1
if not errorlevel 1 goto :music
echo failed> .venv\extras.failed
echo.
echo The picture library could not be installed, so /profile shows a text card instead. The rest of the bot works fine.
echo The details are saved in the file extras-install.log.
echo.

:music
rem ---- 5. The music add-ons. These are optional: if one can't be installed the bot still starts, only /music is affected.
if not exist requirements-music.txt goto :run
fc /b requirements-music.txt .venv\requirements-music.installed >nul 2>nul
if not errorlevel 1 goto :ytdlp
fc /b requirements-music.txt .venv\requirements-music.failed >nul 2>nul
if not errorlevel 1 goto :musicskipped
echo Installing the music add-ons. The first time this can take a few minutes...
if exist music-install.log del music-install.log
set "MUSICOK=1"
for /f "usebackq eol=# tokens=*" %%L in ("requirements-music.txt") do (
    "%VPY%" -m pip install --disable-pip-version-check -q "%%L" >> music-install.log 2>&1
    if errorlevel 1 set "MUSICOK="
)
if not defined MUSICOK goto :musicfailed
copy /y requirements-music.txt .venv\requirements-music.installed >nul
goto :ytdlp

:musicfailed
copy /y requirements-music.txt .venv\requirements-music.failed >nul
echo.
echo Some of the music add-ons could not be installed, so the music commands will not work yet.
echo The rest of the bot works fine. The details are saved in the file music-install.log.
if defined NEWPY goto :newpy
echo Type /music check in Discord to see what is missing.
echo.
goto :ytdlp

:newpy
echo.
echo Most likely your Python is too new for the music add-ons. To fix it, install Python 3.13 from
echo https://www.python.org/downloads/ and double-click this file again. It sets itself up again
echo with that Python, and your data and settings stay as they are.
echo.
goto :ytdlp

:musicskipped
echo The music add-ons did not install last time, so they are skipped.
echo To try again: install Python 3.13 from https://www.python.org/downloads/ and double-click this file again,
echo or delete the folder named .venv next to this file and double-click it again.
echo.
goto :ytdlp

:ytdlp
rem Websites change often, so keep yt-dlp up to date. If this fails, for example because there is no internet, that is fine.
if not exist .venv\requirements-music.installed goto :run
"%VPY%" -m pip install -U --disable-pip-version-check -q "yt-dlp[default]" >nul 2>nul

:run
echo.
echo Starting the bot. Keep this window open: closing it stops the bot.
echo.
"%VPY%" main.py
echo.
echo The bot has stopped. Scroll up to see why.
pause
exit /b

:nopython
echo Python 3.10 or newer was not found on this computer.
echo.
echo   1. Download Python 3.13 from https://www.python.org/downloads/
echo   2. In the installer, tick "Add python.exe to PATH" at the bottom, then click Install Now.
echo   3. Double-click this file again.
echo.
pause
exit /b 1

:noenv
echo The settings file named .env is missing.
echo Copy .env.example to .env, then paste your bot token after DISCORD_TOKEN=
echo.
pause
exit /b 1

:fail
echo.
echo Something went wrong while setting up. Read the messages above, fix the problem, then run this file again.
pause
exit /b 1

:trypython
if defined PY exit /b 0
py -%1 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY=py -%1"
exit /b 0
