@echo off
rem GX8 Bench: the one start file (since 2026-11-24; start-bench-playback.bat is gone).
rem Starts the emulator page on this PC and opens it in the browser. Nothing here talks to the
rem camera. Close this window (or press Ctrl-C) to stop it.
rem Playback works (tools\emu\bench.py --playback) and the card is a copy of the project folder
rem sdcard\ (see sdcard\README.md). First start, after the emulator changed, or after the files in
rem sdcard\ changed: about a minute to "buttons ready"; it then saves its state, and later starts
rem go on from there in a few seconds.
rem Other cards (these boot from power-on every time, no saved state):
rem   drag JPG / RW2 files onto this file          -> a card holding those files
rem   sdcard\DCIM empty                            -> the two sample pictures, else six test pictures
rem Live view (since 2026-11-25): the firmware's picture layer is on (bench.py --live) and shows a
rem   still picture: the first picture file in the project folder sensor\, else a test chart
rem   (see sensor\README.md). Exposure, white balance and focus do not change the picture; the
rem   Photo Style does, by a guess of ours from the firmware's own numbers (tools\emu\exp_look.py).
rem Lens: the stand-in 15 mm F1.7 is on by default (owner, 2026-11-25; AFS and the AF area show);
rem   start-bench.bat --lens none   starts with no lens: the camera asks for the focal length at
rem   power-on, as the body does without a lens (the default from 2026-11-24 to 2026-11-25).
rem Options are passed on to bench.py, e.g.:  start-bench.bat --fresh   (boot from power-on again)
cd /d "%~dp0"
title GX8 Bench - close this window to stop
echo Starting GX8 Bench on http://127.0.0.1:8731/  (this PC only)
echo Wait for "buttons ready" on the page. Close this window or press Ctrl-C to stop.
echo.
start "" "http://127.0.0.1:8731/"
if "%~1"=="" goto nofiles
if exist "%~1" goto dragged
:nofiles
dir /b /s /a-d "sdcard\DCIM" >nul 2>nul
if not errorlevel 1 goto folder
if exist "dev\playback\out\samples_web\tmp_GX8INBI00200.JPG" goto samples
echo Card: six test pictures.
"C:\Python314\python.exe" -P tools\emu\bench.py --playback --live --lens 15mm --pictures 6 %*
goto done
:dragged
echo Card: the files dragged onto this start file.
"C:\Python314\python.exe" -P tools\emu\bench.py --playback --live --lens 15mm --files %*
goto done
:folder
echo Card: a copy of the project folder sdcard\
"C:\Python314\python.exe" -P tools\emu\bench.py --playback --live --lens 15mm --card-folder %*
goto done
:samples
echo Card: the two sample pictures.
"C:\Python314\python.exe" -P tools\emu\bench.py --playback --live --lens 15mm --files "dev\playback\out\samples_web\tmp_GX8INBI00200.JPG" "dev\playback\out\samples_web\tmp_GX8hSLI00200NR0.JPG" %*
:done
echo.
echo GX8 Bench has stopped.
pause
