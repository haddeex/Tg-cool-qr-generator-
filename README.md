# ⚡ AI QR Generator Bot
Developer: @quitsoul

## Features
13 QR styles, custom colours, logo QR, WiFi/UPI/vCard/WhatsApp/email/SMS/phone/location QR,
AI art QR (presets + custom prompt), scan & decode, Free/Premium limits, redeem codes,
referrals, dashboard, force-join, admin panel, broadcast.

## 1. Keys collect karo
1. **Bot token:** @BotFather → `/newbot` → token copy.
2. **Admin ID:** @userinfobot se apni numeric ID.
3. **Force-join channel:** channel banao aur **bot ko usme admin** banao. `FORCE_CHANNELS=@channelname`.
   Khali chhodoge to force-join off.
4. **Database:** neon.tech → free project → connection string copy = `DATABASE_URL`.
   (Render ka free Postgres 30 din mein expire hota hai, aur free service ki local files delete ho jaati hain.)
   Supabase use karo to **Session pooler** string lo.
5. **AI art:** dash.cloudflare.com → Workers AI → *Use REST API* → Account ID aur API token.
   Free 10,000 neurons/day (lagbhag 150+ images). Na do to baaki bot chalega, AI art off.

## 2. Local test (optional)
Python 3.12:

    pip install -r requirements.txt
    cp .env.example .env      # values bharo
    python bot.py

Local polling mode deployed webhook hata deta hai, isliye test ke liye alag bot token use karo
(ya baad mein Render service restart karo).

## 3. Render pe deploy
1. ZIP extract karke saari files GitHub ke **private** repo mein push karo (`.env` kabhi nahi):

        git init && git add . && git commit -m "qr bot"
        git branch -M main
        git remote add origin https://github.com/USERNAME/REPO.git
        git push -u origin main
2. render.com → **New → Blueprint** → repo select → env values bharo → Apply.
   Manual: **New → Web Service**, Build `pip install -r requirements.txt`, Start `python bot.py`,
   Instance **Free**, env variables add karo.
3. Logs mein `Bot started (webhook)` dikhe, phir Telegram pe `/start`.
   Webhook URL Render se automatic aata hai.

## 4. Bot ko jagaye rakho
Free service 15 min idle pe so jaati hai (pehla reply ~1 min late). UptimeRobot ya cron-job.org pe
`https://YOUR-APP.onrender.com/` ko har 10 min ping karo. 750 free hours/month ek service ke liye kaafi hain.

## Start command
`python bot.py` and `uvicorn bot:app --host 0.0.0.0 --port $PORT` both work.

## Database and AI notes
Without `DATABASE_URL` the bot uses a **temporary** database: users, premium, codes and referrals
are erased on every restart or redeploy. Set a Neon URL for permanent data.
`POLLINATIONS_API_KEY` (if set) is used for AI art instead of Cloudflare.

## Business card and posters
`/card` (step by step, or `/card Name | Designation | Company | Phone | Email | Website`): front, back and
print-ready PDF with a save-contact QR. `/standee`, `/wificard`, `/poster`: A6 posters. `/bulk`: up to 20 QR in a ZIP.
Fonts: Poppins (OFL, see `fonts/OFL.txt`).

## Commands
User: `/start /styles /art /color /me /refer /redeem /premium`
QR types: `/wifi /upi /vcard /wa /email /sms /phone /geo` (bina data likhe bhejo to format dikhega)
Admin: `/admin /gencode /codes /delcode /addprem /delprem /ban /unban /broadcast`

Examples: `/gencode 30 1 5` = 30 din ke 5 single-use codes.
`/gencode 7 100 DIWALI` = custom code, 100 users.

## Settings
Limits aur referral reward `config.py` mein badlo. Styles `qr_engine.py` ke `STYLES` mein.

## Notes
- AI art QR = AI image + smart QR blending, aur bhejne se pehle scan test hota hai. Ye GPU wala
  ControlNet nahi hai.
- Dark styles (gold/neon/matrix) kuch purane scanners mein scan nahi hote; print se pehle test karo.
- Premium ko Telegram ke andar **bechna** ho to Telegram Stars use karna zaroori hai (digital goods rule).

## Troubleshooting
| Problem | Fix |
|---|---|
| Join karne ke baad bhi "join karo" | Bot ko channel admin banao; FORCE_CHANNELS check karo |
| Database error | DATABASE_URL poora aur sahi paste karo |
| AI art error | CF Account ID/token check karo, ya daily quota khatam |
| Bot slow pehli baar | Cold start, section 4 dekho |
