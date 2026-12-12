from decimal import Decimal

from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _
from django.utils import timezone


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, email, password, **extra_fields):
        if not email:
            raise ValueError("An email address is required.")
        user = self.model(email=self.normalize_email(email).lower(), **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra_fields):
        if extra_fields.get("role") in {User.Role.ADMIN, User.Role.AREA_ADMIN}:
            raise ValueError("Administrative accounts must use the approved creation workflow.")
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra_fields)

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        if extra_fields.get("role", User.Role.ADMIN) != User.Role.ADMIN:
            raise ValueError("Superusers must have the Super Admin role.")
        extra_fields["role"] = User.Role.ADMIN
        extra_fields.setdefault("is_active", True)
        extra_fields.setdefault("email_verified", True)
        if extra_fields.get("is_staff") is not True or extra_fields.get("is_superuser") is not True:
            raise ValueError("Superusers must have staff and superuser status.")
        return self._create_user(email, password, **extra_fields)


class User(AbstractUser):
    class Role(models.TextChoices):
        FARMER = "farmer", _("Farmer")
        SHOPKEEPER = "shopkeeper", _("Shopkeeper")
        PHARMA = "pharma", _("Pharma Shop")
        COMPANY = "company", _("Company / Mill / Factory")
        WORKER = "worker", _("Farm Worker")
        DELIVERY = "delivery", _("Delivery Partner")
        VEHICLE = "vehicle", _("Vehicle Owner")
        DRIVER = "driver", _("Driver")
        LAB_OWNER = "lab_owner", _("Laboratory Owner / Manager")
        AREA_ADMIN = "area_admin", _("Area Administrator")
        ADMIN = "admin", _("Admin")

    username = None
    email = models.EmailField(unique=True)
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.FARMER)
    phone = models.CharField(max_length=16, blank=True)
    district = models.CharField(max_length=80, blank=True)
    pincode = models.CharField(max_length=10, blank=True)
    state = models.CharField(max_length=80, default="India")
    business_name = models.CharField(max_length=160, blank=True)
    licence_number = models.CharField(max_length=100, blank=True)
    licence_verified = models.BooleanField(default=False)
    skills = models.CharField(max_length=250, blank=True)
    daily_wage = models.DecimalField(max_digits=9, decimal_places=2, null=True, blank=True)
    is_available = models.BooleanField(default=True)
    email_verified = models.BooleanField(default=False)
    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []
    objects = UserManager()

    def __str__(self):
        return self.get_full_name() or self.email


class OTPChallenge(models.Model):
    class Purpose(models.TextChoices):
        VERIFY = "verify", "Verify account"
        RESET = "reset", "Reset password"

    email = models.EmailField(db_index=True)
    purpose = models.CharField(max_length=10, choices=Purpose.choices)
    code_hash = models.CharField(max_length=128)
    attempts = models.PositiveSmallIntegerField(default=0)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["email", "purpose", "created_at"])]


class LoginAttempt(models.Model):
    email = models.CharField(max_length=254, db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True, db_index=True)
    successful = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)


class Listing(models.Model):
    class MediaType(models.TextChoices):
        IMAGE = "image", "Image"
        VIDEO = "video", "Video"

    class Category(models.TextChoices):
        CROPS = "crops", _("Crops & produce")
        SEEDS = "seeds", _("Seeds")
        FERTILIZER = "fertilizer", _("Fertilizer")
        CROP_CARE = "crop_care", _("Crop protection")
        ANIMAL_HEALTH = "animal_health", _("Animal health")
        EQUIPMENT = "equipment", _("Equipment & tools")
        OTHER = "other", _("Other")

    seller = models.ForeignKey(User, on_delete=models.CASCADE, related_name="listings")
    title = models.CharField(max_length=140)
    description = models.TextField()
    category = models.CharField(max_length=20, choices=Category.choices)
    price = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0.01)])
    quantity = models.DecimalField(max_digits=12, decimal_places=3, validators=[MinValueValidator(0)])
    unit = models.CharField(max_length=24, default="kg")
    district = models.CharField(max_length=80)
    image_url = models.URLField(blank=True)
    media_type = models.CharField(max_length=8, choices=MediaType.choices, default=MediaType.IMAGE)
    active = models.BooleanField(default=True)
    verified = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title


class Order(models.Model):
    class Status(models.TextChoices):
        PLACED = "placed", "Placed"
        ACCEPTED = "accepted", "Accepted"
        READY = "ready", "Ready"
        OUT_FOR_DELIVERY = "out_for_delivery", "Out for delivery"
        DELIVERED = "delivered", "Delivered"
        CANCELLED = "cancelled", "Cancelled"

    class PaymentMethod(models.TextChoices):
        COD = "cod", "Cash on delivery"
        RAZORPAY = "razorpay", "Razorpay"

    listing = models.ForeignKey(Listing, on_delete=models.PROTECT, related_name="orders")
    buyer = models.ForeignKey(User, on_delete=models.PROTECT, related_name="purchases")
    seller = models.ForeignKey(User, on_delete=models.PROTECT, related_name="sales")
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    total = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.PLACED)
    payment_method = models.CharField(max_length=10, choices=PaymentMethod.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class Job(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        FILLED = "filled", "Filled"
        CLOSED = "closed", "Closed"

    farmer = models.ForeignKey(User, on_delete=models.CASCADE, related_name="jobs")
    title = models.CharField(max_length=140)
    description = models.TextField()
    district = models.CharField(max_length=80)
    daily_wage = models.DecimalField(max_digits=9, decimal_places=2, validators=[MinValueValidator(0)])
    work_date = models.DateField()
    workers_needed = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    created_at = models.DateTimeField(auto_now_add=True)


class JobApplication(models.Model):
    class Status(models.TextChoices):
        APPLIED = "applied", "Applied"
        SELECTED = "selected", "Selected"
        DECLINED = "declined", "Not selected"

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="applications")
    worker = models.ForeignKey(User, on_delete=models.CASCADE, related_name="job_applications")
    message = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.APPLIED)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["job", "worker"], name="unique_worker_job_application")]


class BulkRequirement(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        FULFILLED = "fulfilled", "Fulfilled"
        CLOSED = "closed", "Closed"

    company = models.ForeignKey(User, on_delete=models.CASCADE, related_name="bulk_requirements")
    title = models.CharField(max_length=140)
    description = models.TextField()
    category = models.CharField(max_length=20, choices=Listing.Category.choices)
    quantity = models.DecimalField(max_digits=12, decimal_places=3, validators=[MinValueValidator(0.001)])
    unit = models.CharField(max_length=24, default="kg")
    district = models.CharField(max_length=80)
    target_price = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0.01)])
    closes_on = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class FarmerOffer(models.Model):
    class Status(models.TextChoices):
        OFFERED = "offered", "Offered"
        SELECTED = "selected", "Selected"
        DECLINED = "declined", "Not selected"

    requirement = models.ForeignKey(BulkRequirement, on_delete=models.CASCADE, related_name="offers")
    farmer = models.ForeignKey(User, on_delete=models.CASCADE, related_name="bulk_offers")
    quantity = models.DecimalField(max_digits=12, decimal_places=3, validators=[MinValueValidator(0.001)])
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0.01)])
    message = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OFFERED)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["requirement", "farmer"], name="unique_farmer_bulk_offer")
        ]
        ordering = ["-created_at"]


class BulkOrder(models.Model):
    class Status(models.TextChoices):
        PLACED = "placed", "Placed"
        ACCEPTED = "accepted", "Accepted"
        READY = "ready", "Ready"
        DELIVERED = "delivered", "Delivered"
        CANCELLED = "cancelled", "Cancelled"

    offer = models.OneToOneField(FarmerOffer, on_delete=models.PROTECT, related_name="bulk_order")
    company = models.ForeignKey(User, on_delete=models.PROTECT, related_name="bulk_purchases")
    farmer = models.ForeignKey(User, on_delete=models.PROTECT, related_name="bulk_sales")
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    total = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PLACED)
    created_at = models.DateTimeField(auto_now_add=True)


class Vehicle(models.Model):
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="vehicles")
    vehicle_type = models.CharField(max_length=80)
    registration_number = models.CharField(max_length=20)
    capacity_kg = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(1)])
    rate_per_km = models.DecimalField(max_digits=9, decimal_places=2, validators=[MinValueValidator(0)])
    district = models.CharField(max_length=80)
    active = models.BooleanField(default=True)


class VehicleBooking(models.Model):
    class Status(models.TextChoices):
        REQUESTED = "requested", "Requested"
        APPROVED = "approved", "Approved"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT, related_name="bookings")
    requester = models.ForeignKey(User, on_delete=models.PROTECT, related_name="vehicle_bookings")
    pickup_at = models.DateTimeField()
    duration_hours = models.DecimalField(
        max_digits=5, decimal_places=2, default=1, validators=[MinValueValidator(Decimal("0.25"))]
    )
    pickup_district = models.CharField(max_length=80)
    destination = models.CharField(max_length=180)
    distance_km = models.DecimalField(max_digits=9, decimal_places=2, validators=[MinValueValidator(1)])
    estimated_total = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.REQUESTED)
    created_at = models.DateTimeField(auto_now_add=True)


class DeliveryTask(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Available"
        ACCEPTED = "accepted", "Accepted"
        PICKED_UP = "picked_up", "Picked up"
        DELIVERED = "delivered", "Delivered"

    order = models.OneToOneField(Order, on_delete=models.CASCADE, related_name="delivery_task")
    partner = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="delivery_tasks", null=True, blank=True
    )
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)
    earnings = models.DecimalField(max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    created_at = models.DateTimeField(auto_now_add=True)


class Review(models.Model):
    order = models.OneToOneField(Order, on_delete=models.CASCADE, related_name="review")
    reviewer = models.ForeignKey(User, on_delete=models.PROTECT, related_name="reviews")
    rating = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    comment = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class Notification(models.Model):
    recipient = models.ForeignKey(User, on_delete=models.CASCADE, related_name="notifications")
    message = models.CharField(max_length=240)
    url = models.CharField(max_length=250, default="/dashboard/")
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class VerificationDocument(models.Model):
    class Kind(models.TextChoices):
        PHARMACY_LICENCE = "pharmacy_licence", _("Pharmacy licence")
        BUSINESS = "business", _("Business document")
        IDENTITY = "identity", _("Identity document")
        OTHER = "other", _("Other document")

    class Status(models.TextChoices):
        PENDING = "pending", _("Pending review")
        VERIFIED = "verified", _("Verified")
        REJECTED = "rejected", _("Rejected")

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="verification_documents")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    public_id = models.CharField(max_length=255, unique=True)
    resource_type = models.CharField(max_length=8, choices=[("image", "Image"), ("raw", "Document")])
    file_format = models.CharField(max_length=8)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    reviewer = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        related_name="reviewed_documents",
        null=True,
        blank=True,
    )
    review_note = models.CharField(max_length=500, blank=True)
    submitted_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-submitted_at"]


class Payment(models.Model):
    class Status(models.TextChoices):
        CREATED = "created", "Created"
        PAID = "paid", "Paid"
        FAILED = "failed", "Failed"
        REFUNDED = "refunded", "Refunded"

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="payments")
    gateway_order_id = models.CharField(max_length=100, unique=True, null=True, blank=True)
    gateway_payment_id = models.CharField(max_length=100, unique=True, null=True, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.CREATED)
    event_id = models.CharField(max_length=120, unique=True, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class SellerLedger(models.Model):
    order = models.OneToOneField(
        Order, on_delete=models.PROTECT, related_name="seller_ledger", null=True, blank=True
    )
    bulk_order = models.OneToOneField(
        BulkOrder, on_delete=models.PROTECT, related_name="seller_ledger", null=True, blank=True
    )
    seller = models.ForeignKey(User, on_delete=models.PROTECT, related_name="ledger_entries")
    amount_owed = models.DecimalField(max_digits=12, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(order__isnull=False, bulk_order__isnull=True)
                           | models.Q(order__isnull=True, bulk_order__isnull=False)),
                name="ledger_has_one_order",
            )
        ]


class DriverProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="driver_profile")
    licence_number = models.CharField(max_length=100)
    licence_type = models.CharField(max_length=80)
    licence_expiry = models.DateField()
    licence_document_id = models.CharField(max_length=255)
    licence_document_format = models.CharField(max_length=8)
    experience_years = models.PositiveSmallIntegerField(default=0)
    service_districts = models.CharField(max_length=1000)
    approved = models.BooleanField(default=False)
    is_available = models.BooleanField(default=True)

    @property
    def licence_valid(self):
        return self.licence_expiry >= timezone.localdate()


class DriverTrip(models.Model):
    class Status(models.TextChoices):
        REQUESTED = "requested", _("Requested")
        ACCEPTED = "accepted", _("Accepted")
        REJECTED = "rejected", _("Rejected")
        IN_PROGRESS = "in_progress", _("In progress")
        COMPLETED = "completed", _("Completed")
        CANCELLED = "cancelled", _("Cancelled")

    driver = models.ForeignKey(DriverProfile, on_delete=models.PROTECT, related_name="trips")
    requester = models.ForeignKey(User, on_delete=models.PROTECT, related_name="driver_trip_requests")
    vehicle = models.ForeignKey(Vehicle, on_delete=models.SET_NULL, null=True, blank=True, related_name="driver_trips")
    pickup_at = models.DateTimeField()
    duration_hours = models.DecimalField(max_digits=5, decimal_places=2, default=1)
    pickup_district = models.CharField(max_length=80)
    destination = models.CharField(max_length=180)
    agreed_earnings = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0)])
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.REQUESTED)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["pickup_at"]


class LabProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="lab_profile")
    lab_name = models.CharField(max_length=160)
    registration_number = models.CharField(max_length=120)
    address = models.CharField(max_length=300)
    service_areas = models.CharField(max_length=1000)
    registration_document_id = models.CharField(max_length=255)
    registration_document_format = models.CharField(max_length=8)
    approved = models.BooleanField(default=False)


class LabTest(models.Model):
    class Category(models.TextChoices):
        SOIL = "soil", _("Soil testing")
        WATER = "water", _("Water testing")
        SEED = "seed", _("Seed testing")
        CROP = "crop", _("Crop testing")

    lab = models.ForeignKey(LabProfile, on_delete=models.CASCADE, related_name="tests")
    name = models.CharField(max_length=140)
    category = models.CharField(max_length=10, choices=Category.choices)
    description = models.TextField()
    price = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    turnaround_days = models.PositiveSmallIntegerField(default=3)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)


class LabBooking(models.Model):
    class Status(models.TextChoices):
        REQUESTED = "requested", _("Requested")
        CONFIRMED = "confirmed", _("Confirmed")
        SAMPLE_RECEIVED = "sample_received", _("Sample received")
        PROCESSING = "processing", _("Processing")
        REPORT_READY = "report_ready", _("Report ready")
        COMPLETED = "completed", _("Completed")
        CANCELLED = "cancelled", _("Cancelled")

    class PaymentMethod(models.TextChoices):
        COD = "cod", _("Cash")
        RAZORPAY = "razorpay", _("Razorpay")

    farmer = models.ForeignKey(User, on_delete=models.PROTECT, related_name="lab_bookings")
    lab = models.ForeignKey(LabProfile, on_delete=models.PROTECT, related_name="bookings")
    test = models.ForeignKey(LabTest, on_delete=models.PROTECT, related_name="bookings")
    sample_description = models.CharField(max_length=300)
    sample_status = models.CharField(max_length=120, blank=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    payment_method = models.CharField(max_length=10, choices=PaymentMethod.choices)
    payment_status = models.CharField(max_length=12, default="pending")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.REQUESTED)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]


class LabPayment(models.Model):
    booking = models.ForeignKey(LabBooking, on_delete=models.PROTECT, related_name="payments")
    gateway_order_id = models.CharField(max_length=100, unique=True)
    gateway_payment_id = models.CharField(max_length=100, unique=True, null=True, blank=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=10, choices=Payment.Status.choices, default=Payment.Status.CREATED)
    event_id = models.CharField(max_length=120, unique=True, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class LabReport(models.Model):
    booking = models.OneToOneField(LabBooking, on_delete=models.CASCADE, related_name="report")
    public_id = models.CharField(max_length=255, unique=True)
    file_format = models.CharField(max_length=8)
    uploaded_at = models.DateTimeField(auto_now_add=True)


class ServiceArea(models.Model):
    district = models.CharField(max_length=80, blank=True)
    pincode = models.CharField(max_length=10, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=~(models.Q(district="") & models.Q(pincode="")),
                name="service_area_has_location",
            ),
            models.UniqueConstraint(fields=["district", "pincode"], name="unique_service_area"),
        ]
        ordering = ["district", "pincode"]

    def __str__(self):
        return self.district or self.pincode


class AreaAdminAssignment(models.Model):
    administrator = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="area_assignments",
        limit_choices_to={"role": User.Role.AREA_ADMIN},
    )
    area = models.ForeignKey(ServiceArea, on_delete=models.CASCADE, related_name="administrators")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["administrator", "area"], name="unique_area_admin_assignment")
        ]


class AdminInvitation(models.Model):
    email = models.EmailField()
    token_hash = models.CharField(max_length=128, unique=True)
    areas = models.ManyToManyField(ServiceArea, related_name="admin_invitations")
    invited_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="sent_admin_invitations")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    accepted_at = models.DateTimeField(null=True, blank=True)


class Complaint(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", _("Open")
        INVESTIGATING = "investigating", _("Investigating")
        RESOLVED = "resolved", _("Resolved")
        ESCALATED = "escalated", _("Escalated to Super Admin")

    submitted_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="complaints")
    subject = models.CharField(max_length=160)
    description = models.TextField()
    district = models.CharField(max_length=80, blank=True)
    pincode = models.CharField(max_length=10, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    resolution_note = models.TextField(blank=True)
    assigned_admin = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="assigned_complaints",
        limit_choices_to={"role": User.Role.AREA_ADMIN},
    )
    escalated = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]


class AdminAuditLog(models.Model):
    actor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="admin_audit_events")
    action = models.CharField(max_length=80)
    target_type = models.CharField(max_length=80)
    target_id = models.CharField(max_length=80, blank=True)
    summary = models.CharField(max_length=500)
    details = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
