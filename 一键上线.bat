@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo ============================================
echo  zd-license 一键上线（建仓 + 推送 + 打标签）
echo ============================================
echo.
echo 需要一次性 GitHub Token：
echo   经典令牌勾 repo
echo   或 Fine-grained: Contents=Read and write, Releases=Read and write
echo   生成地址 https://github.com/settings/tokens
echo.

set "GH_TOKEN="
set /p GH_TOKEN=粘贴 Token:
if "%GH_TOKEN%"=="" (echo 没填 Token & pause & exit /b 1)

set "GH_REPO=yjy110627/zd-license"
set /p INPUT=仓库名（回车用 %GH_REPO%）:
if not "%INPUT%"=="" set "GH_REPO=%INPUT%"

echo.
python tools\zdrelease.py bootstrap --token %GH_TOKEN% --repo %GH_REPO% --dir .
if errorlevel 1 (echo 推送失败，检查 Token 权限 & pause & exit /b 1)

echo.
echo ============================================
echo  下一步（服务端上线，按顺序执行）
echo ============================================
echo   npm i -g wrangler@3
echo   wrangler login
echo   wrangler d1 create zd-license
echo   ^(把 database_id 填进 wrangler.toml^)
echo   wrangler d1 execute zd-license --remote --file=./schema.sql
echo   python tools\genkeys.py
echo   wrangler secret put ED_PRIV_PKCS8
echo   wrangler secret put LICENSE_HMAC_KEY
echo   wrangler secret put APP_SECRET
echo   wrangler secret put ADMIN_TOKEN
echo   wrangler secret put GH_TOKEN      ^(同一个 Token^)
echo   wrangler deploy
echo.
echo 仓库地址 https://github.com/%GH_REPO%
pause
