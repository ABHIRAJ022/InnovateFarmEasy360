# InnovateFarmEasy360

InnovateFarmEasy360 is a Django marketplace for India's farming ecosystem: farmers,
shopkeepers, licensed agri-medical shops, companies and mills, farm workers,
delivery partners, vehicle owners, drivers and agricultural testing laboratories.
It uses server-rendered Django templates,
vanilla JavaScript, SQLite for local development and Neon PostgreSQL in
production.

The public roles also include tractor dealerships and equipment/tool dealers.
They can submit tractor inventory, equipment for sale or rent, and handle
farmer enquiries from their own dashboards.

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

Administrators also complete an email OTP challenge after password
authentication. If mail delivery is not configured, administrator sign-in is
denied rather than bypassing the second step.

## Role profiles, approval and access

Registration collects common contact/location details, language, terms
acceptance and only the selected role's profile fields. Email verification
places new accounts into pending approval; until approved, a member can update
their profile and submit private verification documents only. Super Admins
invite Area Administrators and assign districts/pincodes plus per-area review
capabilities. Role groups and Django permissions are provisioned after
migrations; requests also check account state, ownership and assigned area.
Area Administrator permissions start empty by default. Existing assignments
whose permissions came from the previous permissive default are cleared by
migration; a Super Admin must explicitly grant each capability.

### Tractor and equipment dealers

Register at `/register/tractor_dealer/` or `/register/equipment_dealer/`.
Tractor dealers provide their dealership details and comma-separated brands;
equipment dealers provide their business details and categories. Both verify
their email, submit private dealership certificates from their profile, and
wait for an Area Administrator to approve the account and documents. A tractor
dealer's badge appears only when every declared brand certificate has been
verified; equipment dealers need a verified business document. Each listing
then goes through a separate Area Administrator approval before becoming
public.

Approved farmers can browse `/tractors/` and `/equipment/`, filter the
inventory, compare tractors, request quotations or test drives, and submit
equipment purchase/rental requests. Tractor sales are enquiry/quotation and
booking-deposit workflows only; they do not collect full online tractor
payment. Dealers accept or reject requests and see contact details only after
acceptance. Equipment rentals are capacity-checked for overlapping time ranges
under a database transaction; accepted requests can be marked delivered and
returned. Unaccepted requests expire after 48 hours and are expired lazily
when the board or a dashboard is opened (no worker is required).

To try the roles locally:

1. Register one account for each dealer role, verify both email OTPs, then
   submit the brand certificates/business document through each profile.
2. Sign in as an Area Administrator assigned to the dealers' districts with
   `users`, `documents` and `listings` permissions. Approve the dealer accounts,
   verify the certificates (all tractor brands), then approve each submitted
   listing. No dealer can approve their own account, document or listing.
3. Register/approve a farmer. Add new and used tractors and both sale and rent
   equipment listings as the respective dealers; check that drafts/pending
   listings are not public until approved.
4. As the farmer, filter and compare entries, request a tractor quotation or
   test drive, and request a sale/rental. Accept it as the correct dealer and
   verify that only those two parties then see one another's contact details.
   Record a tractor deposit and sale manually. For rentals, accept overlapping
   quantities up to stock, then verify an overlapping request beyond capacity
   remains unaccepted; a non-overlapping request should succeed.
5. To run focused automated role checks without touching a configured Neon
   database:

   ```bash
   DEBUG=True DATABASE_URL=sqlite:////tmp/innovatefarmdealer.sqlite3 \
     python manage.py test market.tests.DealerRoleWorkflowTests
   ```

Product and vehicle listings submitted from member forms remain pending and
are not public until reviewed. Editing a product listing submits the changes
for review again. Rejections and suspensions require a reason. Vehicle rental
requests and approvals require current insurance and PUC dates. Unaccepted
vehicle, driver, delivery and laboratory requests expire after 48 hours and
cannot be accepted after expiry. Delivery partners have a database-enforced
one-active-delivery limit; a laboratory may have at most ten active requests.

Earning members can save bank or UPI payout details after account approval
from their profile. Values are encrypted using `PAYOUT_ENCRYPTION_KEY` (or
`SECRET_KEY` when the optional key is unset); only masked values are displayed.
Set a stable dedicated encryption key before collecting live payout details
and preserve it when moving or restoring the database. Aadhaar numbers are not
collected.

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
   - `PAYOUT_ENCRYPTION_KEY`: a stable secret for encrypted bank/UPI payout details.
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
    their assigned area and selected capabilities, and try a direct URL for an
    out-of-area user; it must return 404 without changing that user's account.
    Review the audit log.
    Area Administrators are not Django staff and cannot access `/admin/`.
12. Sign in as an Area Administrator and confirm that email OTP is required.
    Verify that a pending account cannot open marketplace or workflow actions,
    a newly submitted listing is not public until approval, and rejection or
    suspension without a reason is refused.
13. Submit approved-role payout details and confirm only masked values are
    displayed; inspect the database to verify account and UPI strings are not
    stored as plaintext. Do not enter Aadhaar details.
14. As a delivery partner, start two simultaneous claims for the same task and
    confirm exactly one partner is assigned. Try to accept a second active
    task and confirm it remains open. Fill a lab's ten active slots and confirm
    an eleventh booking is rejected.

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
