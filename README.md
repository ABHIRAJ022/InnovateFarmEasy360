# InnovateFarmEasy360

InnovateFarmEasy360 is a Django marketplace for India's farming ecosystem: farmers,
shopkeepers, licensed agri-medical shops, companies and mills, farm workers,
delivery partners, vehicle owners, drivers and agricultural testing laboratories.
It uses server-rendered Django templates,
vanilla JavaScript, SQLite for local development and Neon PostgreSQL in
production.

## Run locally

Requirements: Python 3.10 or newer (the pinned Django 5.2 LTS release also
supports Python 3.14).

```bash
git clone https://github.com/ABHIRAJ022/InnovateFarmEasy360.git
cd InnovateFarmEasy360
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(64))"
```

Put the generated value in `SECRET_KEY` in `.env`, then initialize the local
SQLite database and create an administrator:

```bash
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

The local site is at <http://127.0.0.1:8000>. Without an email username,
development uses Django's console email backend; OTP codes are printed in the
runserver terminal. To receive email, set `EMAIL_HOST_USER` and
`EMAIL_HOST_PASSWORD` in `.env`. For Gmail, enable 2-Step Verification and
create a Google App Password; use the 16-character App Password, not your
Google account password. SMTP delivery errors are reported in the application
and server logs.

### Development demo accounts

The demo data command is intentionally disabled unless `DEBUG=True`. It
creates example accounts for each public role, listings, a job, a bulk
requirement, a delivery task and a vehicle booking. Driver and laboratory demo
profiles remain unapproved until reviewed. Administrator accounts are
intentionally excluded: create a Super Admin with `createsuperuser`, then
invite Area Administrators from the Super Admin dashboard.

```bash
python manage.py load_demo_data
```

New demo accounts use `InnovateFarmEasy360Demo1!`; override this for local runs with
the `DEMO_PASSWORD` environment variable. Do not expose demo accounts on a
public deployment.

## Configure integrations

Copy the variables in `.env.example` into the hosting environment. Never commit
`.env` or production credentials.

### Neon PostgreSQL

1. Create a Neon project and database.
2. Copy the PostgreSQL connection string (the direct or pooled Neon URL) into
   `DATABASE_URL`; retain `sslmode=require`. It should begin with
   `postgresql://`.
3. Keep `DEBUG=True` locally if you want to run the application against Neon
   from your workstation. Apply migrations with:

   ```bash
   python manage.py migrate
   ```

4. Create the production administrator against the same database:

   ```bash
   python manage.py createsuperuser
   ```

   Confirm that `DATABASE_URL` points to the intended Neon database before
   running either command. Production startup raises an error if `DEBUG=False`
   and `DATABASE_URL` is absent.

### Cloudinary media uploads

1. Create a Cloudinary account and set `CLOUDINARY_URL`.
2. Create an upload preset named, for example, `innovatefarm_media`. Configure
   it as a **signed** preset and restrict it to JPEG, PNG, WebP, MP4, WebM and
   PDF, with a maximum file size of 10 MB. Ensure the preset supports
   authenticated/private assets for verification documents.
3. Set `CLOUDINARY_UPLOAD_PRESET` to that exact preset name.

Authenticated listing sellers request a short-lived upload signature from
Django and upload directly to Cloudinary; media is not written to the Vercel
filesystem. Account verification documents are uploaded as authenticated,
private Cloudinary assets in a user-scoped folder. Django verifies each asset's
owner folder, type and actual size before saving it. The owner and staff can
open a five-minute signed download link. The browser also checks the media
type and 10 MB size before uploading; the Cloudinary preset is the
authoritative upload restriction.

Driver licences, laboratory accreditation documents and lab reports use the
authenticated Cloudinary type as well. A farmer can download only reports
belonging to their booking; the laboratory that performed the test and the
Super Admin can also access them. Area Administrators can review documents only
for users in their assigned districts or pincodes.

### Razorpay test mode

1. Create a Razorpay account and enable test mode.
2. Set `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET` to the test credentials.
3. Configure a webhook pointing to
   `https://YOUR_DOMAIN/payments/razorpay/webhook/`, subscribe to payment
   captured/failed and refund processed events, and set its signing secret as
   `RAZORPAY_WEBHOOK_SECRET`.
4. Complete a test checkout and verify the payment history and seller ledger
   in the dashboard/admin. The server calculates the amount from the saved
   order; seller balances are recorded but are never automatically paid out.

Cash on delivery is available without Razorpay credentials. Razorpay cannot be
tested until valid test keys and a reachable webhook URL are configured.

## Deploy to Vercel

The project follows Vercel's Django guide:
<https://vercel.com/docs/frameworks/full-stack/django>. Vercel detects
`manage.py`, uses `config.wsgi.application`, and collects files from
`STATIC_ROOT`; this application does not require a separate `api/index.py`, a
Node framework or background workers.

Local development uses Django's static-file finder with `runserver` and stable
`/static/` URLs, including when a local `.env` sets `DEBUG=False`. Production
uses Django's standard `StaticFilesStorage`, which keeps template URLs stable
and does not require a static manifest at runtime.
Vercel runs `collectstatic --noinput` through `vercel.json`, then publishes the
files from `STATIC_ROOT` at `/static/` through its CDN. All templates load
first-party assets using Django's `{% static %}` template tag. Do not copy
assets into `staticfiles/` manually.

Only when `CODESPACES=true` outside Vercel, settings allow forwarded
`*.app.github.dev` hosts and origins, localhost on ports 8000, and the HTTPS
proxy headers/cookies used by the Codespaces port forward. Vercel keeps the
explicit `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` values configured for its
real domain; the Codespaces wildcard is never enabled there.

1. Push the repository to GitHub and import it into Vercel:

   ```bash
   git add .
   git commit -m "Build InnovateFarmEasy360 platform"
   git push origin main
   ```

2. In Vercel, import the GitHub repository. Leave the project root at the
   repository root. Add the environment variables for **Production** (and
   Preview if you want preview deployments):
   - `SECRET_KEY`: a unique, random production key.
   - `DEBUG`: `False`.
   - `DATABASE_URL`: Neon PostgreSQL URL with SSL enabled.
   - `ALLOWED_HOSTS`: your exact Vercel hostname and any custom domain, comma
     separated (for example `innovatefarm.vercel.app,app.example.in`).
   - `CSRF_TRUSTED_ORIGINS`: full HTTPS origins, comma separated (for example
     `https://innovatefarm.vercel.app,https://app.example.in`).
   - `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS`, `EMAIL_HOST_USER`,
     `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`.
   - `CLOUDINARY_URL`, `CLOUDINARY_UPLOAD_PRESET`.
   - `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`.
   - `SITE_URL`: the canonical HTTPS origin.
3. Deploy. Vercel's Python runtime serves the WSGI app and its build command
   collects CSS, JavaScript and other static files for the CDN.
4. Apply migrations from a trusted local machine with production environment
   variables loaded (or with `DATABASE_URL` set to the Neon URL):

   ```bash
   python manage.py migrate
   ```

   Do not run migrations as a side effect of a serverless request or on every
   deployment. Create the first admin with `python manage.py createsuperuser`
   using the same Neon connection.
5. In Vercel project settings, add the final deployed hostname to `ALLOWED_HOSTS`
   and its HTTPS origin to `CSRF_TRUSTED_ORIGINS`, then redeploy.

Vercel's Django integration serves the app through serverless functions. Use
the external Neon and Cloudinary services for persistent state/media; local
filesystem uploads and background workers are not used.

## Smoke test a live deployment

1. Open `/health/` and confirm `{"status":"ok"}`.
2. Register a farmer and a shopkeeper with different email addresses, verify
   their OTPs, and confirm each lands on their own dashboard.
3. Create a crop listing, search by district and category, then place a small
   cash-on-delivery order from the shopkeeper account.
4. Accept and mark the order ready as the farmer; accept and complete its
   delivery as a delivery partner. Confirm that phone numbers appear only
   after acceptance and that the buyer can submit a review after delivery.
5. Post/apply/select a farm job and post/respond to a bulk requirement. Add a
   vehicle, request a booking as another member, approve it and verify an
   overlapping booking is rejected.
6. Complete a Razorpay test checkout and confirm the signed webhook updates the
   payment record. Verify a bad webhook signature is rejected.
7. Submit a pharmacy licence document from the profile page and approve it in
   `/admin/`; verify the resulting pharmacy licence and its listings. Check
   listings, users, roles, private document review and payment/ledger entries
   from `/admin/`.
8. As an administrator, record the agreed delivery fee on a completed delivery
   task. Confirm it appears as the delivery partner's recorded earnings; no
   automatic payout is made.
9. Register a Driver and a Laboratory Owner/Manager, verify each email OTP,
   then confirm both profiles remain pending until an administrator approves
   them. Approve a driver, request and accept a future trip, and confirm an
   expired licence or overlapping trip is rejected.
10. Approve a laboratory, add a soil/water/seed/crop test, book it as a farmer,
    move the sample through its statuses, upload a private PDF report and check
    that another farmer receives a forbidden response when requesting its URL.
11. From the Super Admin dashboard, add a service area and invite an Area
    Administrator by email. Accept the invitation, verify the admin sees only
    their assigned area, and try a direct URL for an out-of-area user; it must
    return 404 without changing that user's account. Review the audit log.
    Area Administrators are not Django staff and cannot access `/admin/`.

## Checks and tests

```bash
python manage.py check
python manage.py test
python manage.py check --deploy
```

For an isolated local SQLite test run even when `.env` points to Neon, use
`DEBUG=True DATABASE_URL= python manage.py test`.

For the deploy check, use a production-like environment with a strong
`SECRET_KEY`, `DEBUG=False`, a valid `DATABASE_URL`, and appropriate host and
CSRF settings. Static assets are in `static/market/`; templates are in
`templates/market/`. English, Hindi and Gujarati are configured as Django
languages; compiled translation catalogs are in `locale/`.
