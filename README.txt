ScholarHunt
===========

This copy is prepared for VERCEL. Step-by-step: see DEPLOY-ON-VERCEL.txt

LOCAL TEST (optional, needs Python 3.12+)
    pip install -r requirements.txt
    python app.py        -> http://localhost:5000   (uses a local SQLite file in the "data" folder)

ADMIN
Press "Admin" (top right). User name: admin
Password: the value you set as ADMIN_PASSWORD on Vercel (never write it here).
Change it under "Zernio keys & settings" any time.

FIRST SETUP
1. Zernio keys & settings -> add your API key(s). Connect your social accounts in Zernio first.
2. Tick the accounts that should receive posts.
3. Do one test with "Post now" and check every platform.
   (The website address in the social links is filled in automatically on Vercel.
   Enter your own domain in the settings if you use one.)

QUEUE
- Admin > Queue & posts has a "Posts per day" box (default 8, up to 48). Posts go out one by one through the
  German day, starting at 00:00: 8 a day = 00:00, 03:00, 06:00 ... 21:00; 12 a day = every 2 hours.
- Oldest first. A post added today goes out tomorrow at the earliest.
- Something has to call /api/cron/queue every 5-15 minutes. On Vercel's free Hobby plan the built-in cron
  runs only once a day, so use the GitHub workflow in .github/workflows/queue.yml (see GEMINI-SETUP.txt, step 6).
- If runs are missed, the next runs catch up one post at a time with half a slot of space between them.

IMAGE LIBRARY
- Admin > Image library: upload many pictures at once (thumbnail + social picture per scholarship, named after it).
  Gemini uses them one by one for new posts and each used picture gets a tick. See GEMINI-SETUP.txt, step 4b.

GEMINI CONNECTOR
- Admin > Gemini connector. Read GEMINI-SETUP.txt.

SOCIAL MEDIA TEXT
- Social networks accept plain text only. Bullets, numbering and line breaks are kept;
  headings/bold can be shown with Unicode bold letters. Colour and size are website only.
- Unicode bold letters are hard for screen readers and search; untick the box if you prefer.
- X, Bluesky, Threads and other short networks get a shortened copy.
- YouTube and WhatsApp are skipped. Reddit, Discord, Pinterest and Snapchat may need
  extra settings that this app does not ask for (Pinterest uses your first board).

SEARCH ENGINES (nothing visible changes)
The page head carries a description, canonical link, social preview tags and structured data (WebSite,
Organization, Article). /sitemap.xml lists every published post and /robots.txt points to it. Admin, forms and
search results are marked noindex. Fill in "Public website address" in Admin > Settings so links use your domain.
Only social links you saved in Admin > Settings go into the structured data, never the placeholder ones.

EMAILING SUBSCRIBERS (Resend)
Every time a post is published (queue, "Publish now" or the Gemini connector) all subscribers get one email
with a short excerpt, a link to the post and a personal unsubscribe link.
Setup: RESEND_API_KEY in Vercel (Environment Variables), a domain verified in Resend, and the public website
address filled in under Admin > Settings. Mails are sent from "Umair from ScholarHunt <admin@scholarhunt.site>"; set
MAIL_FROM in Vercel to change that. Replies go to the Contact email in Settings (or to the sender).
Admin > Settings has a "Send test email" button and a switch to turn emailing off. On a published post,
"Email subscribers" sends it to anyone who has not received it yet (for example after an interrupted send).

WHERE DATA LIVES (on Vercel)
Everything is in your Postgres database (Neon): posts, images, Zernio API keys, password hash,
subscriber emails. Nothing is written to Vercel's disk. API keys are stored as plain text in the
database, so keep your database login private.

FORGOT THE PASSWORD
Open the database SQL editor (Vercel -> Storage -> your database) and run:
    DELETE FROM settings WHERE key='password';
Then set ADMIN_PASSWORD in Vercel to a new value and redeploy; the next start stores it as the new password.
