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
- Variables: SECRET_KEY, DEBUG, DATABASE_URL, EMAIL_HOST_USER,
  EMAIL_HOST_PASSWORD, CLOUDINARY_URL, RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET,
  RAZORPAY_WEBHOOK_SECRET
- Write a README with exact steps for Neon migrations, admin creation, GitHub
  push, Vercel deployment and live testing
