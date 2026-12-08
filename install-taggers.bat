@echo off
rem CandyCaption: install (or bring up to date) the three taggers of the hybrid tagging systems.
rem Run this in the app folder instead of "uv sync" once you use Hybrid A or Hybrid B.
rem Step 1 installs PyTorch and the tagger libraries. Step 2 swaps in the PyTorch build that can use an
rem NVIDIA graphics card: on Windows the usual download has none, and the taggers would run on the CPU.

echo Step 1 of 2: installing the tagger libraries (a few GB the first time)...
uv sync --extra taggers
if errorlevel 1 goto failed

echo Step 2 of 2: swapping in the NVIDIA build of PyTorch...
uv pip install --reinstall-package torch --reinstall-package torchvision torch==2.15.0 torchvision==0.29.2 --index-url https://download.pytorch.org/whl/cu132
if errorlevel 1 goto failed

echo.
echo Done. Start the app as usual:  uv run candycaption serve
goto end

:failed
echo.
echo Something went wrong above. Nothing in your dataset was touched. Copy the lines above and send them over.

:end
pause
