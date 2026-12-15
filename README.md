# Technology Internship Automation

A local-first Python workspace for finding public technology internship leads, checking job pages, matching them against profile facts and local PDF resumes, tracking applications, and preparing email drafts for review. SQLite is the source of truth. Draft-only mode is the default; no command sends mail unless the user has approved that exact draft and it passes the send checks.

## What it does

- Searches multiple role categories with bounded DDGS queries, trying Bing first and isolating provider failures; also reads public Greenhouse and Lever board endpoints discovered from results.
- Supplements web search with Jobicy's no-key APAC internship feed. Jobicy listings retain their source URL and attribution; the public feed covers remote jobs published within its recent-feed window.
- Keeps search-result leads in DISCOVERED state. A direct, robots-permitted job page must be rechecked before the listing becomes eligible for a draft.
- Extracts JobPosting JSON-LD when present, location, description, dates, skills, and salary where published.
- Classifies listings with the editable data/role_taxonomy.json; irrelevant job families are filtered.
- Infers company domains as leads. Contact emails are recorded only when explicitly shown in a public source. Email pattern guessing and LinkedIn scraping are not used.
- Scans whichever resume PDFs exist, reports missing categories, and chooses the closest available resume for a match.
- Scores skills, verified projects, resume overlap, role, location, and eligibility. Missing optional skills are reported without automatically rejecting a listing.
- Generates editable drafts from profile data and publicly evidenced projects. The templates do not ask an AI service to invent claims. Optional local Ollama job-description summaries are available through a separate helper.
- Tracks statuses, applications, search history, opt-outs, drafts, and mail events in SQLite. WAL mode and timestamped backups support recovery.
- Provides a local Streamlit dashboard and a durable local overnight scheduler.

## Important limits

Public search indexes and site availability change. A search lead is not proof of an open job. This project does not promise complete coverage, recruiter responses, or email deliverability. Search uses DDGS providers plus a no-key Jobicy APAC internship feed and directly accessible Greenhouse and Lever endpoints; it does not scrape LinkedIn, bypass logins/CAPTCHAs, or automate restricted job boards. Workday, Wellfound, university, government, and other pages can still appear in search results, but there is no dedicated connector for every site.

The app cannot reliably establish a company's legal identity, a contact's current job, an email inbox's deliverability, or an opening's status if the employer page blocks access or omits job data. It fails closed where a direct job page or robots rules cannot be checked. You should review the source before applying. Public emails start as PUBLICLY_LISTED_UNVERIFIED; manually inspect their cited source and mark them verified before a send can pass. Search providers can rate-limit or block requests; search queries are sent to the configured public providers in `config.py`.

The project profile and contact lists are local user data and are excluded from Git. Copy `data/profile.example.json` to `data/profile.json` and edit it before generating personalized drafts. Keep resume PDFs and Gmail credentials local as well. Uploaded PDFs are saved under a unique local filename and are not overwritten; image-only or protected files may still need manual review.

## Project files

    config.py                 Paths, limits, weights, and runtime settings
    main.py                   CLI
    database.py               SQLite schema, persistence, backup helpers
    pipeline.py               Discovery, enrichment, matching, and drafts
    data/profile.example.json Profile template; copy to data/profile.json
    data/role_taxonomy.json   Editable role taxonomy and search terms
    data/skills.json          Skill aliases and categories
    data/projects.json        Verified and unverified project facts
    discovery/                Search, extraction, ATS adapters, classification
    enrichment/               Domains, company classification, public contacts
    matching/                 PDF parsing, skill extraction, matching and ranking
    outreach/                 Templates, grounded drafts, previews, optional Ollama
    mailer/                   Approval, Gmail SMTP, opt-out and safety checks
    tracking/                 Applications, analytics, morning report
    dashboard/                Local Streamlit dashboard
    resumes/                  Add your own role-specific PDF resumes here
    tests/                    Offline pytest suite

## Install on Windows

Use Python 3.11 or newer. From this folder in PowerShell:

    py -3.11 -m venv .venv
    .\.venv\Scripts\Activate.ps1
    python -m pip install --upgrade pip
    pip install -r requirements.txt

This project uses free/open-source Python packages. No paid API key or cloud database is required. DDGS searches use public DuckDuckGo results, which can be rate-limited or unavailable.

The Python dependency list is in `requirements.txt`. GitHub Actions uses the same file and Python 3.11. It runs `compileall` and the offline test suite on every push and pull request to `main`.

## First run and profile setup

    python main.py init

Initialization creates local folders and the SQLite schema, seeds project facts in data/projects.json, scans the resume folder, and writes exports/missing_resumes.json. It does not create fake PDFs or overwrite existing resumes, profile JSON, taxonomy, or other user data. For a fresh checkout, copy `data/profile.example.json` to `data/profile.json` and edit the local file.

Edit data/profile.json locally. Keep each link's `verified` flag true only after checking it. Confirm education and availability fields before relying on them.

## Environment variables and free providers

Copy `.env.example` to `.env` only when local SMTP sending is intentionally configured. The application does not require API keys for job search.

| Variable | Purpose | Default |
| --- | --- | --- |
| `TIA_DATABASE` | SQLite database path; useful for a separate test or workspace database | `data/internships.sqlite3` |
| `TIA_LOG_LEVEL` | Python log level | `INFO` |
| `GMAIL_ADDRESS` | Gmail sender used only after manual draft approval | unset |
| `GMAIL_APP_PASSWORD` | Gmail app password; never use an account password | unset |
| `OLLAMA_URL` | Optional local Ollama endpoint | `http://localhost:11434` |
| `OLLAMA_MODEL` | Optional local model name for the separate summarizer helper | `llama3.2` |

Search uses the free DDGS search adapter with provider fallback. The backend order and request limits are configured in `config.py` (`SEARCH_BACKENDS`, timeouts, and delays). Jobicy's public API and public Greenhouse/Lever board feeds are queried without keys. Public services can return empty results, block requests, or apply rate limits; provider diagnostics in the dashboard report the most recent observed response and do not make background health-check requests.

The project knowledge file starts with public repositories verified from the GitHub profile and README pages:

- Echo: voice transcription, Ollama, FastAPI/WebSockets, React, Electron.
- ModelBench: tabular ML, scikit-learn pipelines, evaluation, reproducible reports.
- ApplyDesk: job search and application tracking workspace.
- Stanford Dog Breed Recognition: PyTorch/EfficientNet-B0 study; the repository documents 82.26% top-1 accuracy and 81.22% macro F1 on its official test split.
- SiteSentry: robots-aware website scanner and portable reports.

The initial TODO Application, Resume ATS, and Student Management System notes remain marked UNVERIFIED; they are excluded from email personalization. Edit data/projects.json with repository evidence before marking a project verified.

## Resume files

Place real PDFs in `resumes/` using these supported names, or upload a PDF from the Resumes tab in the dashboard and select its role category:

- resume_data_analytics.pdf
- resume_ai_ml.pdf
- resume_data_science.pdf
- resume_data_engineering.pdf
- resume_software_development.pdf
- resume_full_stack.pdf
- resume_python_developer.pdf
- resume_cloud_devops.pdf
- resume_cybersecurity.pdf
- resume_universal_tech.pdf

Scan or rescan after changes:

    python main.py resumes scan

PDF parsing extracts text locally. Image-only or protected PDFs may have no extractable text. When no suitable resume exists, the app records the gap and leaves the attachment empty for review.

## Discover, verify, and match

    python main.py discover --all-roles
    python main.py discover --role ai_ml
    python main.py discover --location Pune
    python main.py discover --location India
    python main.py verify-job --id 12
    python main.py match
    python main.py enrich

Role keys are the keys in data/role_taxonomy.json; add titles under a category's `roles` and matching phrases under `keywords` to extend search and classification without editing Python. Use python main.py discover --help for flags. discover stores result leads as unverified. Draft generation rechecks direct pages only if their robots rules allow access, checks for relevant internship content, and records the verification time. An HTTP or parsing failure leaves the listing ineligible for draft preparation.

The enrichment command can infer a domain from public job URLs and look for public email addresses in search result snippets. It never synthesizes recruiter email patterns. Add a public contact you personally reviewed with:

    python main.py contact add --company "Example Company" --email "recruiter@example.com" --name "Recruiter Name" --title "Technical Recruiter" --source-url "https://company.example/about/team"
    python main.py verify-contact --id 1 --source-url "https://company.example/about/team"

The local data/contacts.csv file is ignored as user data. Automated test fixtures use fictional addresses and are not imported.

## Draft review and sending

    python main.py drafts generate
    python main.py drafts generate --proactive
    python main.py preview
    python main.py approvals
    python main.py approve --id 1
    python main.py send --id 1

Active-listing draft generation rechecks job pages. It requires a relevant verified opening and a contact with an explicitly public address. The optional proactive mode requires a verified technology company page, an official careers page, public company context, and no verified open listing. A send also requires manual contact verification, an individual approval no older than seven days, unchanged draft content and resume, an active job status, no duplicate recipient/company send, no opt-out, available daily capacity, a weekday business-hour window in Asia/Kolkata, and the minimum delay since the previous send.

Sending is off unless you configure local Gmail credentials. Copy .env.example to .env, then set GMAIL_ADDRESS and GMAIL_APP_PASSWORD. To create a Gmail App Password:

1. Enable Google 2-Step Verification.
2. Open Google Account security settings.
3. Find App Passwords, if the account is eligible.
4. Generate an App Password for this application.
5. Store it in the local .env file.
6. Never share or commit it.

Check SMTP authentication without sending:

    python main.py smtp-check

Passwords are never included in logs. Delivery is still subject to Gmail and recipient-provider policies. There are no automatic sends or follow-ups. Use python main.py unsubscribe --email address@example.com for opt-out suppression, and python main.py pause for an emergency pause.

## Morning workflow and dashboard

Run a single preparation pipeline when wanted:

    python main.py pipeline

Keep the app running locally for nightly preparation at 2:00 AM IST:

    python main.py schedule

The next run is stored in SQLite and overdue runs are picked up after a restart. The scheduler prepares discovery, matching, drafts, and a morning report; it never sends email. Configure the run hour with --hour. Review the morning report:

    python main.py report --morning
    python main.py track --job-id 12 --status APPLIED --notes "Submitted on company site"

Start the local dashboard:

    python main.py dashboard

The dashboard provides search controls, role/location/company/work-mode/relevance filters, job and application links, resume upload and coverage, match explanations, source-linked contacts, editable drafts, individual approval, guarded sending, provider diagnostics, and search history. Empty results and unavailable sources are shown with guidance. It binds locally using Streamlit defaults; do not expose it to the public internet.

## Free local deployment

The application can run at no service cost on a local computer with Python and SQLite. This is the supported deployment model for personal resumes, contact records, and email drafts. No public deployment has been made. The dashboard does not include user authentication, and free hosted file systems may discard local SQLite data, so do not publish this app or upload personal data to a public instance. A hosted deployment needs authentication, persistent private storage, and a deployment-specific security review first. Keep Gmail credentials out of any shared or public runtime.

## CLI reference

    python main.py init
    python main.py discover --all-roles
    python main.py enrich
    python main.py resumes scan
    python main.py match
    python main.py drafts generate
    python main.py preview
    python main.py approvals
    python main.py approve --id ID
    python main.py send --id ID
    python main.py stats
    python main.py export --format csv
    python main.py report --morning
    python main.py pipeline
    python main.py pause
    python main.py resume
    python main.py --help

Additional commands include verify-job, verify-contact, reject, unsubscribe, contact add, smtp-check, dashboard, schedule, demo, backup, and track. A sent active-listing email is recorded as SENT in its application history; proactive inquiries without a job record remain email events only.

Record a delivery bounce explicitly if Gmail or the recipient provider reports one:

    python main.py bounce --id 1 --detail "Mailbox unavailable"

The recipient is suppressed after a bounce.

The offline demonstration exercises a fixture in a temporary SQLite database, creates a fictional draft, and sends nothing:

    python main.py demo

## Tests and troubleshooting

Run tests without internet access or real email:

    pytest -q

python -m compileall -q .

If DDGS is rate-limited, wait for the provider cooldown or use the dashboard's last-observed provider diagnostics. Search results are cached locally, so repeat searches may use the previous result until the cache expires. A missing browser dashboard dependency is resolved with `python -m pip install -r requirements.txt`. If a PDF has no extracted text, export a text-selectable PDF from your editor. If SMTP fails, check Gmail App Password eligibility, account security settings, network access to smtp.gmail.com:587, and the local `.env` values; the app does not retry permanent errors. The GitHub Actions workflow does not contact job providers or send mail.

## Privacy and safety

Profile data, resume text, contact records, application history, and drafts stay in local files and SQLite. Discovery sends query text to the public search providers listed in `config.py` through DDGS, and makes public HTTP requests to pages selected for review. Ollama, if run locally, receives only the job text passed to its helper. No OpenAI API calls are made. Do not store credentials in source files. Review public-source terms and applicable privacy and anti-spam rules before contacting anyone.
