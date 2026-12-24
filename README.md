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

Put the generated value in `DJANGO_SIGNING_VALUE` in `.env`, then initialize the local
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
places new accounts into pending approval; the assigned Area Administrator
reviews users in covered areas, and the Super Admin handles unassigned areas.
Until approved, a member cannot sign in; rejected applicants can correct their
profile or documents and resubmit. People can also apply for Area Admin access
on the separate application page; verified applications go only to the Super
Admin, who selects final areas. Nobody can register as Super Admin.
Role groups and Django permissions are provisioned after migrations; requests
also check account state, ownership and assigned area. Area Administrator
permissions start empty by default. Existing assignments whose permissions
came from the previous permissive default are cleared by migration; a Super
Admin must explicitly grant each capability.

### Tractor and equipment dealers

Register at `/register/tractor_dealer/` or `/register/equipment_dealer/`.
Tractor dealers provide their dealership details and comma-separated brands;
equipment dealers provide their business details and categories. Both verify
their email, submit private dealership certificates from their profile, and
wait for the Super Admin to approve the account and documents. A tractor
dealer's badge appears only when every declared brand certificate has been
verified; equipment dealers need a verified business document. Each listing
then goes through a separate Super Admin approval before becoming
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
2. The Area Administrator can inspect users and submitted materials for their
   assigned districts. The Super Admin approves the dealer accounts,
   certificates (all tractor brands), and each submitted listing. No applicant
   or owner can approve their own account, document or listing.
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
from `/payout/`; the form requires the current password and emails an
account notice after a successful change. Values are encrypted using `PAYOUT_ENCRYPTION_KEY` (or
`DJANGO_SIGNING_VALUE` when the optional key is unset); only masked values are displayed.
Set a stable dedicated encryption key before collecting live payout details
and preserve it when moving or restoring the database. Aadhaar numbers are not
collected.

### Separate account pages

After signing in, use the account tabs in the hamburger menu:

- `/profile/` edits common contact and language details plus fields for
  the signed-in role. Licence expiry dates are changed by submitting a new
  document, not by editing the profile.
- `/documents/` shows only the current role's documents and their
  review/expiry status. Uploads go to private Cloudinary storage and remain
  pending until the Super Admin decision; rejected items show the reason.
  Vehicle-owner documents are associated with one of that user's vehicles.
  Farm workers have no required uploads; administrator accounts have no
  business-document page.
- `/payout/` is available only to approved earning roles.
- `/payments/` shows purchases, payments, refunds and recorded
  earnings belonging to the signed-in account.
- `/security/` changes the password after confirming the old password and
  provides a sign-out action.

The previous `/account/profile/`, `/account/documents/`, `/account/payout/`,
`/account/payments/` and `/account/security/` URLs permanently redirect to
these short routes. The payment history page at `/payments/` is an exact route
and does not overlap payment verification or the Razorpay webhook paths.

### Test the account approval flow

1. Apply as an Area Admin from `/area-admin/apply/`, verify the email OTP, and
   sign out. The application cannot access admin tools or sign in before
   approval.
2. Create the Super Admin with `python manage.py createsuperuser`. Sign in and
   review the Area Admin application in `/super-admin/`; approve it and assign
   a district/pincode. Use a second browser session for the new Area Admin.
3. Register a farmer whose district/pincode matches the Area Admin assignment
   and complete email OTP. Confirm login remains blocked while pending. In the
   Area Admin dashboard, search and review the farmer, then approve the
   account.
4. Sign in as the farmer. Check the role-specific profile, upload an optional
   land record, and verify that the account page shows it as pending. The Area
   Admin can inspect it but cannot approve it; the Super Admin approves or
   rejects it from the review queue. Confirm the farmer sees the decision and
   rejection reason.
5. Repeat with a farmer in an unassigned area and confirm the request appears
   for the Super Admin. Try opening the other-area farmer's review URL while
   signed in as the Area Admin and confirm access is denied.
6. For the account pages, also try a document type from another role, a
   vehicle owned by another user, a payout update with an incorrect password,
   and a payment history containing another account's records. Each operation
   must be rejected or return only the signed-in user's data.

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
   from your workstation. For local development migrations, run:

   ```bash
   python manage.py migrate
   ```

   For production, do not use this command; use the release checklist and
   `scripts/migrate_production.sh` with Neon's direct URL.
4. Create the production administrator against the same database:

   ```bash
   python manage.py createsuperuser
   ```

   Confirm that `DATABASE_URL` points to the intended Neon database before
   running the administrator command. Production startup raises an error if
   `DEBUG=False` and `DATABASE_URL` is absent.

### Cloudinary media uploads

1. Create a Cloudinary account and set `CLOUDINARY_URL` to its full
   `cloudinary://API_KEY:API_SECRET@CLOUD_NAME` URL.
2. Do not create or set `CLOUDINARY_UPLOAD_PRESET`. Django signs each upload
   directly with the API key and secret from `CLOUDINARY_URL`.

Approved listing sellers request a short-lived upload signature from Django
and upload directly to Cloudinary; media is not written to the Vercel
filesystem. Listing forms support up to five JPEG, PNG or WebP photos (5 MB
each) and one optional MP4 or WebM video (50 MB). Django checks listing
ownership before issuing edit signatures and verifies the returned Cloudinary
asset, folder, format and actual byte size before saving its public ID and
secure URL. Listing media edits remain private until the Super Admin approves
the revision. Vehicle, tractor, equipment and profile image/video forms reuse
the same browser upload component.

Account verification documents are uploaded as authenticated, private
Cloudinary assets in a user-scoped folder. Django verifies each asset's owner
folder, type and actual size before saving it. The owner and staff can open a
five-minute signed download link. The browser checks image and video limits
before upload; Django validates the uploaded asset's actual size.
Upload signatures include both legacy `folder` and dynamic-folder
`asset_folder`/`public_id_prefix` parameters so newly created Cloudinary
environments preserve account-scoped asset paths.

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

With `DEBUG=True`, local development uses Django's static-file finders and
stable `/static/` URLs. With `DEBUG=False` and on Vercel, Django uses
`ManifestStaticFilesStorage`; `{% static %}` then emits content-hashed URLs so
browser/CDN caches fetch new CSS and JavaScript after each change. For local
`DEBUG=False` runs, run `python manage.py collectstatic --noinput` first; the
local static route serves the collected manifest files from `STATIC_ROOT`.

Vercel's Django integration automatically runs `collectstatic` when
`STATIC_ROOT` is configured and serves the collected files at `/static/`
through its CDN. No custom build command is needed. All templates load
first-party assets with Django's `{% static %}` template tag. Do not copy
assets into `staticfiles/` manually. Migrations remain an explicit post-deploy
step and are never run during the build.

Only when `CODESPACES=true` outside Vercel, settings allow forwarded
`*.app.github.dev` hosts and origins, localhost on ports 8000, and the HTTPS
proxy headers/cookies used by the Codespaces port forward. Vercel keeps the
explicit `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` values configured for its
real domain; the Codespaces wildcard is never enabled there.
In Vercel, enable access to System Environment Variables in the project's
Environment Variables settings. Django adds Vercel's exact deployment,
branch, and production hostnames from `VERCEL_URL`,
`VERCEL_BRANCH_URL`, and `VERCEL_PROJECT_PRODUCTION_URL` to
`ALLOWED_HOSTS` and trusts their HTTPS origins for CSRF. Add any custom domain
to `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` as well.

1. Push the repository to GitHub and import it into Vercel:

   ```bash
   git add .
   git commit -m "Build InnovateFarmEasy360 platform"
   git push origin main
   ```

2. In Vercel, import the GitHub repository. Leave the project root at the
   repository root. Add the environment variables for **Production**. During
   import, do not paste the whole `.env` file while assigning its variables to
   both Production and Preview. Add sensitive variables such as
   `DJANGO_SIGNING_VALUE` with **Production only** selected. Vercel rejects a
   Production secret when that same entry also selects Preview, Development,
   or a custom environment. If you need Preview deployments, create a separate
   Preview-only entry for each secret with a distinct value after creating the
   project.
   - `DJANGO_SIGNING_VALUE`: a unique, random production value.
   - `DEBUG`: `False`.
   - `DATABASE_URL`: Neon PostgreSQL URL with SSL enabled.
    - `ALLOWED_HOSTS`: any custom domain, comma separated (for example
       `app.example.in`). Vercel deployment hostnames are added automatically.
   - `CSRF_TRUSTED_ORIGINS`: full HTTPS origins, comma separated (for example
     `https://innovatefarm.vercel.app,https://app.example.in`).
    - `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS`, `EMAIL_HOST_USER`,
       `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`, `SUPPORT_EMAIL`.
   - `CLOUDINARY_URL`: your Cloudinary API URL. No upload preset is required;
     the API secret stays in this server-side environment variable and is never
     sent to the browser.
   - `PAYOUT_ENCRYPTION_KEY`: a stable secret for encrypted bank/UPI payout details.
   - `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`.
   - `SITE_URL`: the canonical HTTPS origin.
3. Deploy. Vercel's Python runtime serves the WSGI app and its build command
   collects CSS, JavaScript and other static files for the CDN.
4. From a trusted local machine or secure CI release step, set
   `DIRECT_DATABASE_URL` to Neon's **direct (non-pooled) PostgreSQL connection
   URL`, `DEBUG=False`, `DJANGO_SIGNING_VALUE`, and the required Django
   settings, then run:

   ```bash
   bash scripts/migrate_production.sh
   ```

   The script prefers `DIRECT_DATABASE_URL`, falls back to `DATABASE_URL`,
   refuses SQLite and reports migration names without printing a database URL.
   Use a direct Neon connection for migration operations; pooled URLs are for
   application traffic. Do not run migrations as a build command or as a
   side effect of a serverless request. Create the first admin with
   `python manage.py createsuperuser` using the same direct connection.
5. In Vercel project settings, add the final deployed hostname to `ALLOWED_HOSTS`
   and its HTTPS origin to `CSRF_TRUSTED_ORIGINS`, then redeploy.

### Release checklist

1. Run `bash scripts/pre_deploy_check.sh` locally or in trusted CI; it uses an
   isolated SQLite database and fails if compile checks, Django checks, tests,
   or migration consistency checks fail.
2. Commit and push the verified release to the deployment branch.
3. Wait for the Vercel production deployment to finish successfully.
4. Run `bash scripts/migrate_production.sh` from a trusted environment with
   `DIRECT_DATABASE_URL` set to the Neon direct (non-pooled) URL and the
   production Django settings (`DEBUG=False` and `DJANGO_SIGNING_VALUE`)
   available. Never paste connection URLs into source files, command arguments,
   or chat.
5. Test the live site: open `/health/` and confirm it returns `{"status":"ok"}`.
   If migrations remain unapplied, the public health response is generic and
   unavailable; sign in as the Super Admin and open `/health/` to see the
   pending migration names. Also open `/`, `/marketplace/`, `/login/`, and
   the intended role dashboard to smoke-test the deployed pages.

Vercel's current [Django deployment documentation](https://vercel.com/docs/frameworks/full-stack/django)
says static assets are collected automatically when `STATIC_ROOT` is set and
that a custom build command is not needed. Production migrations are not run
during build: preview builds, concurrent builds, and builds that are later
canceled or rolled back could change the shared database before the new
application is serving traffic. Keep migrations as the explicit post-deploy
release step above.

Vercel's Django integration serves the app through serverless functions. Use
the external Neon and Cloudinary services for persistent state/media; local
filesystem uploads and background workers are not used.

## Smoke test a live deployment

1. Open `/health/` and confirm `{"status":"ok"}`. This check also verifies
   migration state; detailed pending migration names are shown only to the
   authenticated Super Admin.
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
7. Submit a pharmacy licence document from the profile page. Approve it and
   the resulting pharmacy listings from the custom `/super-admin/` dashboard;
   verify that a missing or expired licence blocks pharmacy sales.
8. As an administrator, record the agreed delivery fee on a completed delivery
   task. Confirm it appears as the delivery partner's recorded earnings; no
   automatic payout is made.
9. Register a Driver and a Laboratory Owner/Manager, verify each email OTP,
   then confirm both profiles remain pending until the Super Admin approves
   their licences/accreditation. Approve a driver, request and accept a future
   trip, and confirm an expired licence or overlapping trip is rejected.
10. Approve a laboratory, add a soil/water/seed/crop test, book it as a farmer,
    move the sample through its statuses, upload a private PDF report and check
    that another farmer receives a forbidden response when requesting its URL.
11. From the Super Admin dashboard, add a service area and either invite an
    Area Administrator or review an OTP-verified application. Assign the
    administrator to the intended areas and capabilities. Verify the admin
    sees only their assigned area and try a direct URL for an out-of-area user;
    it must return 404 without changing that user's account. Review decision
    history and the audit log. Area Administrators are not Django staff.
12. Sign in as an Area Administrator and confirm that email OTP is required.
    Register a farmer in the admin's assigned area: verify email OTP, confirm
    the farmer cannot sign in while pending, then approve from the Area Admin
    dashboard and confirm farmer sign-in succeeds. Register another farmer in
    an uncovered area and verify the request appears in the Super Admin
    dashboard. Verify that pending accounts cannot open marketplace/workflow
    actions and that rejection or suspension without a reason is refused.
13. Submit a product, vehicle or document and verify it remains private until
    the Super Admin approves it. Confirm the Area Administrator can inspect
    items only in assigned areas but cannot approve licences, documents,
    listings, videos, vehicles, tractors, equipment or lab tests.
14. Submit approved-role payout details and confirm only masked values are
    displayed; inspect the database to verify account and UPI strings are not
    stored as plaintext. Do not enter Aadhaar details.
15. As a delivery partner, start two simultaneous claims for the same task and
    confirm exactly one partner is assigned. Try to accept a second active
    task and confirm it remains open. Fill a lab's ten active slots and confirm
    an eleventh booking is rejected.

## Checks and tests

```bash
bash scripts/pre_deploy_check.sh
python manage.py check
python manage.py test
python manage.py check --deploy
```

Focused approval checks:

```bash
DEBUG=True DATABASE_URL=sqlite:////tmp/innovatefarmeasy-approval.sqlite3 \
  python manage.py test market.tests.ApprovalWorkflowTests
```

For an isolated local SQLite test run even when `.env` points to Neon, use
`DEBUG=True DATABASE_URL= EMAIL_HOST_USER=test@example.test python manage.py test`.
The test email address enables notification paths without requiring SMTP
credentials; test OTP emails are captured by Django's in-memory test backend.

For a manual deploy check, use a production-like environment with a strong
`DJANGO_SIGNING_VALUE`, `DEBUG=False`, a valid `DATABASE_URL`, and appropriate
host and CSRF settings. Static assets are in `static/market/`; templates are in
`templates/market/`. English, Hindi and Gujarati are configured as Django
languages; compiled translation catalogs are in `locale/`.
