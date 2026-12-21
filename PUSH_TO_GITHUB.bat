@echo off
rem Sends this whole folder to github.com/Amine-Mhalla/safety-hat-ai (the big datasets in data\ stay out)
cd /d "%~dp0"
git --version >nul 2>&1 || (echo Git is not installed: get it from https://git-scm.com/download/win & pause & exit /b)
if not exist .git (
  git init
  git branch -M main
  git remote add origin https://github.com/Amine-Mhalla/safety-hat-ai.git
)
git config user.name >nul 2>&1 || git config user.name "Amine Mhalla Dit Aounallah"
git config user.email >nul 2>&1 || git config user.email "Amine-Mhalla@users.noreply.github.com"
git add -A
git commit -m "Smart Safety Helmet: supervisor app, ESP-NOW firmware, retrained model (TSYP14 1st place)"
rem --force replaces the old (anonymous) version on GitHub with this folder
git push --force -u origin main
pause
