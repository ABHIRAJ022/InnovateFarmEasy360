from decimal import Decimal
from datetime import timedelta
from urllib.parse import urlsplit

from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _
from django.utils import timezone


def request_expiry():
    return timezone.now() + timedelta(days=2)


def default_area_admin_permissions():
    return []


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
    class AccountStatus(models.TextChoices):
        PENDING = "pending", _("Pending approval")
        APPROVED = "approved", _("Approved")
        REJECTED = "rejected", _("Rejected")
        SUSPENDED = "suspended", _("Suspended")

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
        TRACTOR_DEALER = "tractor_dealer", _("Tractor Dealer")
        EQUIPMENT_DEALER = "equipment_dealer", _("Equipment and Tool Dealer")
        AREA_ADMIN = "area_admin", _("Area Administrator")
        ADMIN = "admin", _("Admin")

    username = None
    email = models.EmailField(unique=True)
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.FARMER)
    phone = models.CharField(max_length=16, blank=True)
    district = models.CharField(max_length=80, blank=True)
    pincode = models.CharField(max_length=10, blank=True)
    state = models.CharField(max_length=80, default="India")
    address = models.CharField(max_length=300, blank=True)
    village = models.CharField(max_length=100, blank=True)
    preferred_language = models.CharField(
        max_length=2,
        choices=[("en", _("English")), ("hi", _("Hindi")), ("gu", _("Gujarati"))],
        default="en",
    )
    profile_photo_url = models.URLField(blank=True)
    terms_accepted_at = models.DateTimeField(null=True, blank=True)
    account_status = models.CharField(
        max_length=12, choices=AccountStatus.choices, default=AccountStatus.APPROVED
    )
    status_reason = models.CharField(max_length=500, blank=True)
    business_name = models.CharField(max_length=160, blank=True)
    company_logo_url = models.URLField(blank=True)
    business_type = models.CharField(max_length=100, blank=True)
    authorised_person = models.CharField(max_length=150, blank=True)
    gstin = models.CharField(max_length=15, blank=True)
    dealer_brands = models.CharField(max_length=500, blank=True)
    dealer_categories = models.CharField(max_length=500, blank=True)
    farm_location = models.CharField(max_length=200, blank=True)
    land_area_acres = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    main_crops = models.CharField(max_length=250, blank=True)
    service_area = models.CharField(max_length=1000, blank=True)
    delivery_vehicle_type = models.CharField(max_length=80, blank=True)
    delivery_vehicle_number = models.CharField(max_length=20, blank=True)
    licence_number = models.CharField(max_length=100, blank=True)
    licence_expiry = models.DateField(null=True, blank=True)
    licence_verified = models.BooleanField(default=False)
    skills = models.CharField(max_length=250, blank=True)
    daily_wage = models.DecimalField(max_digits=9, decimal_places=2, null=True, blank=True)
    is_available = models.BooleanField(default=True)
    email_verified = models.BooleanField(default=False)
    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []
    objects = UserManager()

    class Meta:
        permissions = [
            ("access_farmer", _("Can access the farmer role workspace")),
            ("access_shopkeeper", _("Can access the shopkeeper role workspace")),
            ("access_pharma", _("Can access the pharma shop role workspace")),
            ("access_company", _("Can access the company role workspace")),
            ("access_worker", _("Can access the farm worker role workspace")),
            ("access_delivery", _("Can access the delivery partner role workspace")),
            ("access_vehicle", _("Can access the vehicle owner role workspace")),
            ("access_driver", _("Can access the driver role workspace")),
            ("access_lab_owner", _("Can access the laboratory role workspace")),
            ("access_tractor_dealer", _("Can access the tractor dealer workspace")),
            ("access_equipment_dealer", _("Can access the equipment dealer workspace")),
            ("access_area_admin", _("Can access the area administrator role workspace")),
            ("access_admin", _("Can access the super administrator role workspace")),
        ]

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        from django.contrib.auth.models import Group

        if self.role == self.Role.AREA_ADMIN and self.account_status != self.AccountStatus.APPROVED:
            return
        group = Group.objects.filter(name=f"role:{self.role}").first()
        if group and not self.groups.filter(pk=group.pk).exists():
            self.groups.add(group)

    def __str__(self):
        return self.get_full_name() or self.email

    @property
    def dealer_verified(self):
        if self.account_status != self.AccountStatus.APPROVED:
            return False
        verified_documents = self.verification_documents.filter(
            status=VerificationDocument.Status.VERIFIED
        )
        if self.role == self.Role.TRACTOR_DEALER:
            required_brands = {
                brand.strip().casefold()
                for brand in self.dealer_brands.split(",")
                if brand.strip()
            }
            verified_brands = {
                brand.strip().casefold()
                for brand in verified_documents.filter(
                    kind=VerificationDocument.Kind.DEALER_BRAND_AUTH
                ).values_list("brand_name", flat=True)
                if brand.strip()
            }
            return bool(required_brands) and required_brands.issubset(verified_brands)
        if self.role == self.Role.EQUIPMENT_DEALER:
            return verified_documents.filter(
                kind__in=[
                    VerificationDocument.Kind.BUSINESS,
                    VerificationDocument.Kind.BUSINESS_REGISTRATION,
                ]
            ).exists()
        return False


class OTPChallenge(models.Model):
    class Purpose(models.TextChoices):
        VERIFY = "verify", _("Verify account")
        RESET = "reset", _("Reset password")
        ADMIN_LOGIN = "admin_login", _("Verify administrator login")

    email = models.EmailField(db_index=True)
    purpose = models.CharField(max_length=12, choices=Purpose.choices)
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
    class Status(models.TextChoices):
        DRAFT = "draft", _("Draft")
        PENDING = "pending", _("Pending review")
        APPROVED = "approved", _("Approved")
        REJECTED = "rejected", _("Rejected")

    class MediaType(models.TextChoices):
        IMAGE = "image", _("Image")
        VIDEO = "video", _("Video")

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
    media_assets = models.JSONField(default=list, blank=True)
    active = models.BooleanField(default=False)
    verified = models.BooleanField(default=False)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    review_reason = models.CharField(max_length=500, blank=True)
    pending_changes = models.JSONField(default=dict, blank=True)
    pending_reason = models.CharField(max_length=500, blank=True)
    pending_actor = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="pending_listing_revisions",
    )
    pending_submitted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    @property
    def optimized_image_url(self):
        return next(
            (
                asset["display_url"]
                for asset in self.optimized_media_assets
                if asset.get("resource_type") == "image"
            ),
            "",
        )

    @property
    def optimized_media_assets(self):
        assets = self.media_assets or []
        if not assets and self.image_url:
            assets = [{
                "secure_url": self.image_url,
                "resource_type": "video" if self.media_type == self.MediaType.VIDEO else "image",
            }]
        prepared = []
        for asset in assets:
            if not isinstance(asset, dict) or not asset.get("secure_url"):
                continue
            item = dict(asset)
            url = item["secure_url"]
            parsed = urlsplit(url)
            if parsed.scheme == "https" and parsed.hostname == "res.cloudinary.com":
                if item.get("resource_type") == "image":
                    item["display_url"] = url.replace(
                        "/image/upload/",
                        "/image/upload/f_auto,q_auto,w_900,c_limit/",
                        1,
                    )
                elif item.get("resource_type") == "video":
                    item["poster_url"] = item.get("poster_url") or url.replace(
                        "/video/upload/",
                        "/video/upload/so_0/",
                        1,
                    ).rsplit(".", 1)[0] + ".jpg"
            item.setdefault("display_url", url)
            prepared.append(item)
        return prepared


class StockMovement(models.Model):
    class Type(models.TextChoices):
        ORDER_ACCEPTED = "order_accepted", _("Order accepted")
        ORDER_CANCELLED = "order_cancelled", _("Accepted order cancelled")
        ADJUSTMENT = "adjustment", _("Seller stock adjustment")

    listing = models.ForeignKey(Listing, on_delete=models.PROTECT, related_name="stock_movements")
    order = models.ForeignKey(
        "Order",
        on_delete=models.PROTECT,
        related_name="stock_movements",
        null=True,
        blank=True,
    )
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    movement_type = models.CharField(max_length=20, choices=Type.choices)
    reason = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["order", "movement_type"],
                condition=models.Q(order__isnull=False),
                name="unique_order_stock_movement_type",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(order__isnull=True, movement_type="adjustment")
                    | models.Q(order__isnull=False, movement_type__in=["order_accepted", "order_cancelled"])
                ),
                name="stock_movement_order_type_consistency",
            ),
        ]


class TractorListing(models.Model):
    class Condition(models.TextChoices):
        NEW = "new", _("New")
        USED = "used", _("Used")

    dealer = models.ForeignKey(User, on_delete=models.CASCADE, related_name="tractor_listings")
    brand = models.CharField(max_length=100)
    model_name = models.CharField(max_length=120)
    horsepower = models.PositiveSmallIntegerField()
    year = models.PositiveSmallIntegerField()
    condition = models.CharField(max_length=8, choices=Condition.choices)
    price = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(1)])
    warranty_months = models.PositiveSmallIntegerField(default=0)
    stock = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1)])
    hours_run = models.PositiveIntegerField(null=True, blank=True)
    rc_document_id = models.CharField(max_length=255, blank=True)
    rc_document_format = models.CharField(max_length=8, blank=True)
    rc_document_resource_type = models.CharField(
        max_length=8, choices=[("raw", _("Document")), ("image", _("Image"))], default="raw"
    )
    insurance_document_id = models.CharField(max_length=255, blank=True)
    insurance_document_format = models.CharField(max_length=8, blank=True)
    insurance_document_resource_type = models.CharField(
        max_length=8, choices=[("raw", _("Document")), ("image", _("Image"))], default="raw"
    )
    photos = models.JSONField(default=list, blank=True)
    video_url = models.URLField(blank=True)
    district = models.CharField(max_length=80)
    status = models.CharField(
        max_length=10,
        choices=Listing.Status.choices,
        default=Listing.Status.PENDING,
    )
    review_reason = models.CharField(max_length=500, blank=True)
    active = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(condition="new", hours_run__isnull=True)
                | models.Q(condition="used", hours_run__isnull=False),
                name="tractor_condition_hours_run",
            )
        ]

    def __str__(self):
        return f"{self.brand} {self.model_name} ({self.year})"


class TractorEnquiry(models.Model):
    class RequestType(models.TextChoices):
        ENQUIRY = "enquiry", _("Enquiry")
        TEST_DRIVE = "test_drive", _("Test drive")
        QUOTATION = "quotation", _("Quotation")

    class Status(models.TextChoices):
        REQUESTED = "requested", _("Requested")
        ACCEPTED = "accepted", _("Accepted")
        REJECTED = "rejected", _("Rejected")
        QUOTED = "quoted", _("Quoted")
        SCHEDULED = "scheduled", _("Test drive scheduled")
        BOOKED = "booked", _("Booked")
        SOLD = "sold", _("Sold")
        CANCELLED = "cancelled", _("Cancelled")
        EXPIRED = "expired", _("Expired")

    listing = models.ForeignKey(TractorListing, on_delete=models.PROTECT, related_name="enquiries")
    farmer = models.ForeignKey(User, on_delete=models.PROTECT, related_name="tractor_enquiries")
    request_type = models.CharField(max_length=12, choices=RequestType.choices)
    message = models.CharField(max_length=1000, blank=True)
    scheduled_at = models.DateTimeField(null=True, blank=True)
    quoted_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    booking_deposit = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    deposit_received = models.BooleanField(default=False)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.REQUESTED)
    status_reason = models.CharField(max_length=500, blank=True)
    expires_at = models.DateTimeField(default=request_expiry, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class EquipmentListing(models.Model):
    class Category(models.TextChoices):
        TROLLEY = "trolley", _("Trolley")
        PLOUGH = "plough", _("Plough")
        ROTAVATOR = "rotavator", _("Rotavator")
        SPRAYER = "sprayer", _("Sprayer")
        TOOLS = "tools", _("Tools")
        OTHER = "other", _("Other equipment")

    class ListingType(models.TextChoices):
        SALE = "sale", _("For sale")
        RENT = "rent", _("For rent")

    dealer = models.ForeignKey(User, on_delete=models.CASCADE, related_name="equipment_listings")
    category = models.CharField(max_length=12, choices=Category.choices)
    brand = models.CharField(max_length=100, blank=True)
    model_name = models.CharField(max_length=120)
    specifications = models.TextField()
    compatible_tractor_hp = models.CharField(max_length=80, blank=True)
    listing_type = models.CharField(max_length=4, choices=ListingType.choices)
    price = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(1)])
    deposit = models.DecimalField(
        max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)]
    )
    stock = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)])
    photos = models.JSONField(default=list, blank=True)
    district = models.CharField(max_length=80)
    status = models.CharField(
        max_length=10,
        choices=Listing.Status.choices,
        default=Listing.Status.PENDING,
    )
    review_reason = models.CharField(max_length=500, blank=True)
    active = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_category_display()}: {self.model_name}"


class EquipmentOrder(models.Model):
    class Status(models.TextChoices):
        REQUESTED = "requested", _("Requested")
        ACCEPTED = "accepted", _("Accepted")
        REJECTED = "rejected", _("Rejected")
        DELIVERED = "delivered", _("Delivered")
        RETURNED = "returned", _("Returned")
        CANCELLED = "cancelled", _("Cancelled")
        EXPIRED = "expired", _("Expired")

    listing = models.ForeignKey(EquipmentListing, on_delete=models.PROTECT, related_name="orders")
    buyer = models.ForeignKey(User, on_delete=models.PROTECT, related_name="equipment_orders")
    quantity = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)])
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    deposit_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    rental_start = models.DateTimeField(null=True, blank=True)
    rental_end = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.REQUESTED)
    status_reason = models.CharField(max_length=500, blank=True)
    expires_at = models.DateTimeField(default=request_expiry, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    rental_start__isnull=True,
                    rental_end__isnull=True,
                )
                | models.Q(
                    rental_start__isnull=False,
                    rental_end__isnull=False,
                ),
                name="equipment_order_dates_together",
            )
        ]


class Order(models.Model):
    class Status(models.TextChoices):
        PLACED = "placed", _("Placed")
        ACCEPTED = "accepted", _("Accepted")
        READY = "ready", _("Ready")
        OUT_FOR_DELIVERY = "out_for_delivery", _("Out for delivery")
        DELIVERED = "delivered", _("Delivered")
        CANCELLED = "cancelled", _("Cancelled")
        REJECTED = "rejected", _("Rejected")

    class PaymentMethod(models.TextChoices):
        COD = "cod", _("Cash on delivery")
        RAZORPAY = "razorpay", _("Razorpay")

    listing = models.ForeignKey(Listing, on_delete=models.PROTECT, related_name="orders")
    buyer = models.ForeignKey(User, on_delete=models.PROTECT, related_name="purchases")
    seller = models.ForeignKey(User, on_delete=models.PROTECT, related_name="sales")
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    total = models.DecimalField(max_digits=12, decimal_places=2)
    listing_snapshot = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.PLACED)
    status_reason = models.CharField(max_length=500, blank=True)
    inventory_pre_reserved = models.BooleanField(default=False)
    payment_method = models.CharField(max_length=10, choices=PaymentMethod.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def _listing_snapshot_value(self, key, fallback):
        snapshot = self.listing_snapshot or {}
        return snapshot[key] if key in snapshot else getattr(self.listing, fallback)

    @property
    def listing_title(self):
        return self._listing_snapshot_value("title", "title")

    @property
    def listing_description(self):
        return self._listing_snapshot_value("description", "description")

    @property
    def listing_category(self):
        return self._listing_snapshot_value("category", "category")

    @property
    def listing_unit(self):
        return self._listing_snapshot_value("unit", "unit")

    @property
    def listing_unit_price(self):
        return Decimal(
            str(self._listing_snapshot_value("price", "price"))
        )

    @property
    def listing_district(self):
        return self._listing_snapshot_value("district", "district")


class Job(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", _("Open")
        FILLED = "filled", _("Filled")
        CLOSED = "closed", _("Closed")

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
        APPLIED = "applied", _("Applied")
        SELECTED = "selected", _("Selected")
        DECLINED = "declined", _("Not selected")

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="applications")
    worker = models.ForeignKey(User, on_delete=models.CASCADE, related_name="job_applications")
    message = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.APPLIED)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["job", "worker"], name="unique_worker_job_application")]


class BulkRequirement(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", _("Open")
        FULFILLED = "fulfilled", _("Fulfilled")
        CLOSED = "closed", _("Closed")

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
        OFFERED = "offered", _("Offered")
        SELECTED = "selected", _("Selected")
        DECLINED = "declined", _("Not selected")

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
        PLACED = "placed", _("Placed")
        ACCEPTED = "accepted", _("Accepted")
        READY = "ready", _("Ready")
        DELIVERED = "delivered", _("Delivered")
        CANCELLED = "cancelled", _("Cancelled")

    offer = models.OneToOneField(FarmerOffer, on_delete=models.PROTECT, related_name="bulk_order")
    company = models.ForeignKey(User, on_delete=models.PROTECT, related_name="bulk_purchases")
    farmer = models.ForeignKey(User, on_delete=models.PROTECT, related_name="bulk_sales")
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    total = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PLACED)
    created_at = models.DateTimeField(auto_now_add=True)


class Vehicle(models.Model):
    class ListingType(models.TextChoices):
        RENT = "rent", _("Rent")
        SALE = "sale", _("Sale")

    class Status(models.TextChoices):
        DRAFT = "draft", _("Draft")
        PENDING = "pending", _("Pending review")
        APPROVED = "approved", _("Approved")
        REJECTED = "rejected", _("Rejected")

    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="vehicles")
    vehicle_type = models.CharField(max_length=80)
    registration_number = models.CharField(max_length=20)
    capacity_kg = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(1)])
    rate_per_km = models.DecimalField(max_digits=9, decimal_places=2, validators=[MinValueValidator(0)])
    district = models.CharField(max_length=80)
    listing_type = models.CharField(max_length=8, choices=ListingType.choices, default=ListingType.RENT)
    sale_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    rc_document_id = models.CharField(max_length=255, blank=True)
    insurance_expiry = models.DateField(null=True, blank=True)
    insurance_document_id = models.CharField(max_length=255, blank=True)
    puc_expiry = models.DateField(null=True, blank=True)
    photos = models.JSONField(default=list, blank=True)
    video_url = models.URLField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    review_reason = models.CharField(max_length=500, blank=True)
    active = models.BooleanField(default=False)

    @property
    def documents_valid(self):
        today = timezone.localdate()
        return (
            self.insurance_expiry is not None
            and self.puc_expiry is not None
            and self.insurance_expiry >= today
            and self.puc_expiry >= today
        )


class VehicleBooking(models.Model):
    class Status(models.TextChoices):
        REQUESTED = "requested", _("Requested")
        APPROVED = "approved", _("Approved")
        COMPLETED = "completed", _("Completed")
        CANCELLED = "cancelled", _("Cancelled")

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
    expires_at = models.DateTimeField(default=request_expiry, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)


class DeliveryTask(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", _("Available")
        ACCEPTED = "accepted", _("Accepted")
        PICKED_UP = "picked_up", _("Picked up")
        DELIVERED = "delivered", _("Delivered")
        CANCELLED = "cancelled", _("Cancelled")

    order = models.OneToOneField(Order, on_delete=models.CASCADE, related_name="delivery_task")
    partner = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="delivery_tasks", null=True, blank=True
    )
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)
    expires_at = models.DateTimeField(default=request_expiry, db_index=True)
    earnings = models.DecimalField(max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["partner"],
                condition=models.Q(
                    status__in=["accepted", "picked_up"],
                    partner__isnull=False,
                ),
                name="one_active_delivery_per_partner",
            )
        ]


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
        BUSINESS_REGISTRATION = "biz_registration", _("Business registration")
        GST_CERTIFICATE = "gst_certificate", _("GSTIN certificate")
        AUTHORISATION = "authorisation", _("Authorisation letter")
        SHOP_LICENCE = "shop_licence", _("Shop licence")
        VEHICLE_RC = "vehicle_rc", _("Vehicle RC")
        VEHICLE_INSURANCE = "vehicle_insurance", _("Vehicle insurance")
        VEHICLE_PUC = "vehicle_puc", _("Vehicle PUC")
        DRIVING_LICENCE = "driving_licence", _("Driving licence")
        ACCREDITATION = "accreditation", _("Accreditation or registration certificate")
        LAND_RECORD = "land_record", _("Land record (7/12 extract)")
        DEALER_BRAND_AUTH = "dealer_brand_auth", _("Dealer brand authorisation")
        IDENTITY = "identity", _("Identity document")
        OTHER = "other", _("Other document")

    class Status(models.TextChoices):
        PENDING = "pending", _("Pending review")
        VERIFIED = "verified", _("Verified")
        REJECTED = "rejected", _("Rejected")

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="verification_documents")
    vehicle = models.ForeignKey(
        Vehicle,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="verification_documents",
    )
    kind = models.CharField(max_length=20, choices=Kind.choices)
    brand_name = models.CharField(max_length=100, blank=True)
    expires_on = models.DateField(null=True, blank=True)
    public_id = models.CharField(max_length=255, unique=True)
    resource_type = models.CharField(
        max_length=8,
        choices=[("image", _("Image")), ("raw", _("Document"))],
    )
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
        CREATED = "created", _("Created")
        PAID = "paid", _("Paid")
        FAILED = "failed", _("Failed")
        REFUND_PENDING = "refund_pending", _("Refund pending")
        REFUNDED = "refunded", _("Refunded")

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="payments")
    gateway_order_id = models.CharField(max_length=100, unique=True, null=True, blank=True)
    gateway_payment_id = models.CharField(max_length=100, unique=True, null=True, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=14, choices=Status.choices, default=Status.CREATED)
    event_id = models.CharField(max_length=120, unique=True, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class OrderRefund(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", _("Pending")
        PROCESSED = "processed", _("Processed")
        FAILED = "failed", _("Failed")

    payment = models.OneToOneField(Payment, on_delete=models.PROTECT, related_name="refund")
    gateway_refund_id = models.CharField(max_length=100, unique=True, null=True, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    reason = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class PaymentWebhookEvent(models.Model):
    event_id = models.CharField(max_length=120, unique=True)
    event_type = models.CharField(max_length=80)
    payment = models.ForeignKey(
        Payment, on_delete=models.PROTECT, null=True, blank=True, related_name="webhook_events"
    )
    lab_payment = models.ForeignKey(
        "LabPayment", on_delete=models.PROTECT, null=True, blank=True, related_name="webhook_events"
    )
    created_at = models.DateTimeField(auto_now_add=True)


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


class PayoutDetails(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="payout_details")
    bank_details_encrypted = models.TextField(blank=True)
    bank_account_mask = models.CharField(max_length=32, blank=True)
    upi_id_encrypted = models.TextField(blank=True)
    upi_id_mask = models.CharField(max_length=100, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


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
    review_reason = models.CharField(max_length=500, blank=True)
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
    expires_at = models.DateTimeField(default=request_expiry, db_index=True)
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
    review_reason = models.CharField(max_length=500, blank=True)


class LabTest(models.Model):
    class Category(models.TextChoices):
        SOIL = "soil", _("Soil testing")
        WATER = "water", _("Water testing")
        SEED = "seed", _("Seed testing")
        CROP = "crop", _("Crop testing")

    lab = models.ForeignKey(LabProfile, on_delete=models.CASCADE, related_name="tests")
    status = models.CharField(
        max_length=10,
        choices=Listing.Status.choices,
        default=Listing.Status.PENDING,
    )
    review_reason = models.CharField(max_length=500, blank=True)
    name = models.CharField(max_length=140)
    category = models.CharField(max_length=10, choices=Category.choices)
    description = models.TextField()
    price = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    turnaround_days = models.PositiveSmallIntegerField(default=3)
    active = models.BooleanField(default=False)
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
    expires_at = models.DateTimeField(default=request_expiry, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["lab", "status"])]


class LabPayment(models.Model):
    booking = models.ForeignKey(LabBooking, on_delete=models.PROTECT, related_name="payments")
    gateway_order_id = models.CharField(max_length=100, unique=True)
    gateway_payment_id = models.CharField(max_length=100, unique=True, null=True, blank=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=14, choices=Payment.Status.choices, default=Payment.Status.CREATED)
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
    permissions = models.JSONField(default=default_area_admin_permissions)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["administrator", "area"], name="unique_area_admin_assignment")
        ]


class AreaAdminApplication(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", _("Pending review")
        APPROVED = "approved", _("Approved")
        REJECTED = "rejected", _("Rejected")

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="area_admin_applications")
    requested_areas = models.JSONField(default=list)
    email_verified = models.BooleanField(default=False)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    review_reason = models.CharField(max_length=500, blank=True)
    reviewed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_area_admin_applications",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(status="pending"),
                name="unique_pending_area_admin_application",
            )
        ]


class AdminInvitation(models.Model):
    email = models.EmailField()
    token_hash = models.CharField(max_length=128, unique=True)
    areas = models.ManyToManyField(ServiceArea, related_name="admin_invitations")
    permissions = models.JSONField(default=default_area_admin_permissions)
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
        indexes = [
            models.Index(
                fields=["target_type", "target_id", "created_at"],
                name="admin_target_history_idx",
            )
        ]
