# InnovateFarmEasy360 implementation checklist

## Current approval workflow
- [x] Add a separate OTP-verified Area Admin application, with requested areas and no pre-approval access
- [x] Keep Super Admin creation separate from public registration
- [x] Route verified user approvals by assigned district/pincode and escalate unassigned users
- [x] Block login until approval and provide safe rejected-account correction and resubmission
- [x] Restrict licence, document, listing and major-edit approval to the Super Admin
- [x] Keep Area Admin access read-only for in-area documents and listings
- [x] Provide custom role-scoped dashboards and server-side area/ownership checks
- [x] Use signed short-lived private document downloads
- [x] Audit decisions and reject concurrent or stale duplicate decisions
- [x] Send in-app and email notifications for requests and decisions, including rejection reasons
- [x] Display item decision history on review pages
- [x] Add focused workflow tests, migration, and Hindi/Gujarati translations
- [x] Document the one Super Admin / one Area Admin / one farmer test flow
- [x] Run final migrations, checks and tests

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
- [x] Configure direct Cloudinary signed browser uploads from `CLOUDINARY_URL` with type/size validation
- [x] Store driver licences, lab accreditation and reports as authenticated Cloudinary assets with short-lived private download links

## Pages, design and localization
- [x] Build home, About, Contact, Privacy, Terms and Refund Policy pages
- [x] Implement mobile-first accessible green/earthy UI and responsive navigation
- [x] Add SEO metadata, favicon, custom 404 and 500 pages
- [x] Translate the requested listing and media-upload forms into Hindi/Gujarati; compile catalogs and verify targeted rendered pages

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

## Listing media uploads
- [x] Replace listing image URL/media-type inputs with up to five photo and one video file pickers
- [x] Upload directly from the browser using scoped Cloudinary signatures without an upload preset
- [x] Verify uploaded public IDs, ownership, format and byte limits server-side
- [x] Keep edit media staged until Super Admin approval; retain live media on rejection
- [x] Clean replaced/rejected assets only after the database decision commits and only when unreferenced
- [x] Provide current-media previews, removal, progress, cancellation and retry
- [x] Reuse the shared uploader for vehicle, tractor, equipment and profile/business images
- [x] Apply Hindi and Gujarati translations and update Cloudinary/Vercel setup documentation
- [x] Add signature permission, ownership, size-limit and media-revision tests
- [x] Run the complete test suite, clean SQLite migration and final deployment checks

## Role-specific account pages
- [x] Split profile, documents, payout, payments and security into dedicated routes with shared account navigation
- [x] Limit profile fields and document types to the signed-in role; block administrator business documents and payouts
- [x] Show each document's missing, pending, approved, rejected-with-reason or expired status; support secure re-upload
- [x] Require current password for payout changes and notify the account by email and in-app notice
- [x] Show only the signed-in user's payment, refund and earnings records
- [x] Redirect `/profile/` and update account/dashboard links
- [x] Add role, ownership, expiry/licence, payout and private-download tests; localize new strings
- [x] Document account-page usage and test with Super Admin, Area Admin and farmer accounts
- [x] Run migrations, Django checks, translation audit and tests
