# Origin Telegram Bot (Starter Repo)

## Termux -> GitHub Push Steps
```bash
pkg install -y git unzip
unzip origin-tg-bot-github.zip -d ~/
cd ~/origin_tg_bot
cp .env.example .env
# .env mein apna BOT_TOKEN, ORIGIN_EMAIL, ORIGIN_PASSWORD daalo (ye GitHub par push nahi hoga)

git init
git add .
git commit -m "Initial commit: Origin Telegram Bot"
git branch -M main
git remote add origin https://github.com/<tumhara-username>/<repo-name>.git
git push -u origin main
```
