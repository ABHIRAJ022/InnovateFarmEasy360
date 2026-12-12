# InnovateFarmEasy360 implementation checklist

## Project foundation
- [x] Create Django project and application structure
- [x] Pin Django LTS and add required packages to `requirements.txt`
- [x] Add `.env.example`, `.gitignore`, `python-dotenv` settings and secret handling
- [x] Configure SQLite development and Neon PostgreSQL via `DATABASE_URL`
- [x] Configure Vercel serverless deployment, static collection and no local writes
- [x] Serve CSS/JavaScript via Django static finders locally and hashed collected assets on Vercel
- [x] Create the custom email-authenticated user model before first migration

## Authentication and roles
- [x] Implement nine selectable public roles (including Driver and Laboratory Owner/Manager); prevent either administrator role from public signup
- [x] Build role icon-card registration and common/role-specific profile fields
- [x] Implement hashed six-digit OTP, 10-minute expiry, one use and five attempts
- [x] Enforce 60-second resend cooldown and per-email/IP hourly OTP limits
- [x] Activate accounts only after email verification
- [x] Implement login, logout, OTP password reset and database login rate limiting
- [x] Redirect to own role dashboard and enforce dashboard role permissions
- [x] Add auth, OTP, reset and role-access tests

## Role dashboards and profiles
- [x] Add shared responsive dashboard layout, profile and notifications
- [x] Farmer: crop listings, orders, supplies, jobs and vehicle booking
- [x] Shopkeeper: products, stock, orders and farmer produce
- [x] Pharma Shop: licence, crop-protection and animal-health products
- [x] Company/Mill/Factory: bulk requirements, offers and orders
- [x] Farm Worker: skills, wage, availability and job applications
- [x] Delivery Partner: availability, task acceptance/status and recorded earnings
- [x] Vehicle Owner: vehicles, rates and booking requests
- [x] Admin: user, licence/document, listing and statistics management
- [x] Driver: private licence profile, approval, trip requests, availability, history and earnings
- [x] Laboratory Owner/Manager: private accreditation, tests/prices, bookings, sample statuses and private reports
- [x] Area Administrator: invitation-only account, assigned area dashboard, scoped reviews and complaint handling
- [x] Super Admin: createsuperuser-only access, area administrator invitations/reassignment, global complaint/payment statistics and audit log

## Marketplace and workflows
- [x] Build marketplace search/category/district/price filters
- [x] Implement crop and product listing lifecycle and ownership checks
- [x] Implement order lifecycle and transactional stock protection
- [x] Implement job posting, applications and selection
- [x] Implement transactional vehicle request/approval/completion without overlap
- [x] Enforce exclusive delivery task acceptance and status updates
- [x] Add completion-gated reviews and accepted-request phone visibility
- [x] Add transactional in-app and email notifications
- [x] Add order, permission, booking and delivery exclusivity tests
- [x] Prevent expired driver licences and overlapping accepted trips
- [x] Add lab bookings, cash/Razorpay payments, private report access and completion status
- [x] Add area-scoped complaint handling, escalation and direct-ID authorization checks

## Payments and uploads
- [x] Implement server-priced Razorpay orders and cash on delivery
- [x] Verify Razorpay checkout signatures and signed idempotent webhooks
- [x] Track payment history, failures, refunds and seller balances (no payouts)
- [x] Add payment security/idempotency tests
- [x] Configure Cloudinary signed browser uploads and type/size validation
- [x] Store driver licences, lab accreditation and reports as authenticated Cloudinary assets with short-lived private download links

## Pages, design and localization
- [x] Build home, About, Contact, Privacy, Terms and Refund Policy pages
- [x] Implement mobile-first accessible green/earthy UI and responsive navigation
- [x] Add SEO metadata, favicon, custom 404 and 500 pages
- [ ] Expand Hindi/Gujarati translation coverage across all forms, dashboards, errors and workflows (basic compiled catalogs are included)

## Admin, operations and verification
- [x] Add admin review for accounts, pharma licences, private documents and listings
- [x] Add development-only demo data for each public role; privileged administrator accounts use their restricted creation workflows
- [x] Audit Super Admin model changes and administrator actions
- [x] Add tests for Driver/Lab OTP activation, licence expiry/trip overlap, report privacy, invitation lifecycle and area isolation
- [x] Add email notifications using configurable Gmail SMTP

## Deployment, docs and verification
- [x] Write exact Neon, migrations, superuser, GitHub, Vercel and live-test README
- [x] Create initial migrations and run migrations
- [x] Run Django tests and resolve failures
- [x] Run `python manage.py check --deploy` and resolve deployment warnings
- [x] Verify production startup fails without required `DATABASE_URL`
- [x] Update checklist to reflect implemented and validated features
