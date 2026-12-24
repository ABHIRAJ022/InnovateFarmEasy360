Build the complete "InnovateFarmEasy360" web platform in this repository in one go.
It is for India and connects farmers with shopkeepers, agri-medical (pharma)
shops, companies/mills/factories, farm workers, delivery partners and vehicle
owners.

HOW TO WORK
- First save this whole prompt to .github/copilot-instructions.md and create a
  TODO.md checklist of every feature below.
- Build everything in one continuous run. Do not stop between features or ask
  for confirmation. Tick off TODO.md as you go.
- If a key is missing, add it to .env.example, handle it gracefully and keep
  building. I will put secrets in .env myself.
- No placeholder pages, dummy buttons or "TODO" code.
- Before finishing, run migrations, tests and checks, fix all errors, and tell
  me what works, what is untested and what I must do.

TECH STACK
- Python, latest stable Django LTS
- HTML, CSS, vanilla JavaScript with Django templates (no React or Node
  framework)
- SQLite3 for local development, Neon PostgreSQL for production, selected by
  DATABASE_URL (dj-database-url, psycopg)
- Cloudinary for images and videos, signed uploads directly from the browser
- Razorpay (test mode) and cash on delivery
- Django SMTP with Gmail App Password for OTP and notifications
- Deploy on Vercel: serverless, no background workers, no local file writes
- requirements.txt, python-dotenv, .env.example, .gitignore

ROLES
Farmer, Shopkeeper, Pharma Shop, Company/Mill/Factory, Farm Worker, Delivery
Partner, Vehicle Owner, Admin (never selectable at registration).

AUTHENTICATION
- Custom user model with email login, created before the first migration
- Register by choosing a role with icon cards, then common and role fields
- 6-digit email OTP; account activates only after verification
- Login, logout, forgot and reset password with OTP
- OTP: secrets module, stored hashed, 10-minute expiry, single use,
  5 attempts, 60-second resend cooldown, hourly limit per email and IP
- Database-based login rate limiting
- Redirect each user to their own role dashboard

DASHBOARDS
Shared layout, sidebar on desktop, bottom bar on mobile, profile and
notifications. No user can open another role's dashboard.
- Farmer: sell crops, orders, buy supplies, post jobs, book vehicles
- Shopkeeper: products, stock, orders, farmer produce
- Pharma Shop: licence number, crop-protection and animal-health products
- Company/Mill/Factory: bulk requirements, farmer offers, orders
- Farm Worker: skills, daily wage, availability, job applications
- Delivery Partner: availability, accept tasks, update status, earnings
- Vehicle Owner: vehicles, rates, booking requests
- Admin: users, licence and document verification, listings, statistics

WORKFLOWS
- Marketplace with search and filters by category, district and price
- Orders: placed, accepted, ready, out for delivery, delivered, cancelled
- Jobs: post, apply, select
- Vehicle bookings: request, approve, complete; no double booking
- Delivery: only one partner can accept a task
- Database transactions to stop overselling and double acceptance
- Reviews only after completion; in-app and email notifications
- Show phone numbers only after a request is accepted

PAYMENTS
- Create Razorpay orders on the server with amounts from the database
- Verify signatures on the server; signed, idempotent webhook
- Payment history, failures and refund status
- Record what is owed to each seller; no automatic payouts

PAGES AND DESIGN
- Home, About, Contact, Privacy Policy, Terms, Refund Policy
- Green and earthy theme, mobile-first, large buttons and icons
- English, Hindi and Gujarati with compiled translation files
- Accessible, SEO tags, favicon, 404 and 500 pages

SECURITY AND TESTING
- Server-side login, role and ownership checks on every action
- CSRF protection, secure cookies, upload type and size limits
- Django tests for auth, OTP, permissions, orders and payments
- Development-only demo data for every role
- Run "python manage.py check --deploy" and fix warnings

DEPLOYMENT
- Follow the official Vercel Django documentation
- Set STATIC_ROOT, ALLOWED_HOSTS, CSRF_TRUSTED_ORIGINS, DEBUG=False
- Production must fail to start without DATABASE_URL
- Variables: DJANGO_SIGNING_VALUE, DEBUG, DATABASE_URL, EMAIL_HOST_USER,
  EMAIL_HOST_PASSWORD, CLOUDINARY_URL, RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET,
  RAZORPAY_WEBHOOK_SECRET
- Write a README with exact steps for Neon migrations, admin creation, GitHub
  push, Vercel deployment and live testing

## Current approval workflow (takes precedence over earlier workflow rules)

Implement this approval workflow in InnovateFarmEasy360. Keep existing data
and approved accounts.

### Area Admin registration
- Add a separate "Apply as Area Admin" page with email OTP and requested
  districts/pincodes.
- Send the request to the Super Admin dashboard. The applicant has no admin
  rights and cannot log in until approved.
- The Super Admin approves, rejects with a reason, and assigns the final areas.
- Nobody can register as Super Admin.

### User account approval
- After OTP, route every other role's request to the Area Admin of the user's
  district/pincode; if no Area Admin covers that area, send it to the Super
  Admin.
- Users can log in only after approval. Before then, login shows only Pending
  or Rejected with the reason and a safe way to correct and resubmit details
  and documents.

### Licence, document and listing approval
- Send all licences, documents, products, vehicles, tractors, equipment,
  laboratory tests, videos and major edits to the Super Admin only.
- Nothing is public or usable until the Super Admin approves it.
- Area Admins can view items for their assigned areas but cannot approve them.
- Driving, pharma sales and lab tests remain blocked until the related licence
  is approved and unexpired.

### Custom dashboards
- Do not use Django's `/admin/` for this workflow.
- Super Admin: pending Area Admin applications, documents, listings and
  unassigned users; manage admins and areas; see all users, products, orders
  and complaints.
- Area Admin: pending users, plus users, products and orders from assigned
  areas.
- Both dashboards need counts, search, filters, pagination, detailed review
  pages with full details/photos/documents, Approve, Reject (reason required),
  Suspend and decision history.
- Redirect administrators to their dashboards after login.

### Notifications and security
- Email and create an in-app notice for every new request and decision.
- Enforce role, area, ownership and document permissions server-side.
- Private documents open only through short-lived signed links.
- Prevent self-approval, audit every decision and prevent concurrent duplicate
  decisions.

### Verification
- Add migrations, Hindi and Gujarati translations, and tests for the full
  approval flow, blocked login and blocked out-of-area access.
- Run migrations, Django checks and tests; fix errors.
- Document how to test with one Super Admin, one Area Admin and one farmer.

## Listing media upload requirements
- Replace listing image URL and media type fields with photo/video file pickers:
  up to five JPEG, PNG or WebP images (5 MB each) and one optional MP4 or WebM
  video (50 MB).
- Upload directly from the browser to Cloudinary with a short-lived signed
  request. Never send files through Django or expose the Cloudinary API secret.
- The signature endpoint must require an approved, eligible seller and verify
  listing ownership for edits. The server must fetch each submitted Cloudinary
  asset and verify its account folder, resource type, format, actual byte size
  and secure URL before saving it.
- Keep existing media when no replacement is uploaded. Show current media,
  previews, per-item removal, upload progress, cancellation and retry.
- Store new-listing media with the listing for Super Admin review. For edits,
  stage new and removed media in a pending revision; keep the approved version
  live until approval, then apply all changes transactionally. Rejection must
  leave the live listing unchanged. Clean replaced/rejected assets only after
  the decision commits and only when no live or pending listing references them.
- Reuse one tested upload component on vehicle, tractor, equipment and profile
  image/video forms.
- Support missing `CLOUDINARY_URL` gracefully so text-only listing changes can
  still be saved; document the Cloudinary value required in Vercel without
  adding a preset.
- Translate upload controls and messages into Hindi and Gujarati. Add tests for
  signature permissions, ownership, file limits and the staged-media approval
  flow, then run migrations, Django checks and tests.
