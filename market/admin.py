from django.contrib import admin
from django.contrib import messages
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .models import (
    AdminAuditLog,
    AdminInvitation,
    AreaAdminAssignment,
    DeliveryTask,
    DriverProfile,
    DriverTrip,
    EquipmentListing,
    EquipmentOrder,
    BulkOrder,
    BulkRequirement,
    FarmerOffer,
    Job,
    JobApplication,
    LabBooking,
    LabPayment,
    LabProfile,
    LabReport,
    LabTest,
    Listing,
    LoginAttempt,
    Notification,
    Order,
    OTPChallenge,
    Payment,
    Review,
    SellerLedger,
    ServiceArea,
    TractorEnquiry,
    TractorListing,
    User,
    Vehicle,
    VehicleBooking,
    VerificationDocument,
)
from .services import notify
from .permissions import record_admin_action


@admin.action(description="Verify selected pharmacy licences")
def verify_licences(modeladmin, request, queryset):
    users = queryset.filter(role=User.Role.PHARMA).exclude(pk=request.user.pk)
    count = users.update(licence_verified=True)
    if count:
        record_admin_action(request.user, "pharmacy_licences_verified", users.first(),
                            f"Verified {count} pharmacy licences", request, {"count": count})


@admin.action(description="Approve selected listings")
def approve_listings(modeladmin, request, queryset):
    queryset = queryset.exclude(seller=request.user)
    count = queryset.update(
        verified=True,
        active=True,
        status=Listing.Status.APPROVED,
        review_reason="",
    )
    if count:
        record_admin_action(request.user, "listings_approved", queryset.first(),
                            f"Approved {count} listings", request, {"count": count})


@admin.action(description="Approve selected current vehicle listings")
def approve_vehicles(modeladmin, request, queryset):
    eligible = queryset.exclude(owner=request.user).filter(
        insurance_expiry__gte=timezone.localdate(),
        puc_expiry__gte=timezone.localdate(),
        owner__account_status=User.AccountStatus.APPROVED,
    )
    count = eligible.update(status=Vehicle.Status.APPROVED, active=True, review_reason="")
    if count:
        record_admin_action(
            request.user,
            "vehicles_approved",
            eligible.first(),
            f"Approved {count} vehicle listings with current documents",
            request,
            {"count": count},
        )


@admin.action(description="Verify selected submitted documents")
def verify_documents(modeladmin, request, queryset):
    for document in queryset.exclude(user=request.user).select_related("user"):
        document.status = VerificationDocument.Status.VERIFIED
        document.reviewer = request.user
        document.reviewed_at = timezone.now()
        document.save(update_fields=["status", "reviewer", "reviewed_at"])
        record_admin_action(request.user, "document_verified", document, f"Verified document #{document.pk}", request)
        if document.kind == VerificationDocument.Kind.PHARMACY_LICENCE and document.user.role == User.Role.PHARMA:
            User.objects.filter(pk=document.user_id).update(licence_verified=True)
        notify(document.user, lambda: f"Your {document.get_kind_display().lower()} was verified.")


@admin.action(description="Reject selected submitted documents")
def reject_documents(modeladmin, request, queryset):
    documents = queryset.exclude(user=request.user)
    if documents.filter(review_note="").exists():
        messages.error(request, _("Add a rejection reason to each document before using this action."))
        return
    for document in documents.select_related("user"):
        document.status = VerificationDocument.Status.REJECTED
        document.reviewer = request.user
        document.reviewed_at = timezone.now()
        document.save(update_fields=["status", "reviewer", "reviewed_at"])
        record_admin_action(request.user, "document_rejected", document, f"Rejected document #{document.pk}", request)
        if document.kind == VerificationDocument.Kind.PHARMACY_LICENCE and document.user.role == User.Role.PHARMA:
            User.objects.filter(pk=document.user_id).update(licence_verified=False)
        notify(document.user, lambda: f"Your {document.get_kind_display().lower()} needs attention.")


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    ordering = ("email",)
    list_display = ("email", "first_name", "role", "district", "account_status", "is_active", "licence_verified")
    list_filter = ("role", "account_status", "is_active", "licence_verified", "is_staff")
    search_fields = ("email", "first_name", "last_name", "phone", "licence_number")
    readonly_fields = (
        "role", "is_staff", "is_superuser", "account_status", "status_reason",
        "email_verified", "is_active",
    )
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        (
            "Personal information",
            {"fields": (
                "first_name", "last_name", "phone", "address", "village",
                "district", "pincode", "state", "preferred_language",
                "profile_photo_url",
            )},
        ),
        (
            "Marketplace profile",
            {"fields": (
                "role", "account_status", "status_reason", "business_name",
                "company_logo_url", "business_type", "authorised_person",
                "gstin", "farm_location", "land_area_acres", "main_crops",
                "service_area", "delivery_vehicle_type",
                "delivery_vehicle_number", "licence_number", "licence_expiry",
                "licence_verified", "skills", "daily_wage", "is_available",
                "email_verified", "terms_accepted_at",
            )},
        ),
        ("Permissions", {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")}),
        ("Important dates", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = (
        (None, {"classes": ("wide",), "fields": ("email", "password1", "password2")}),
    )

    def log_addition(self, request, obj, message):
        super().log_addition(request, obj, message)
        record_admin_action(request.user, "user_created", obj, f"Created user {obj.email}", request)

    def save_model(self, request, obj, form, change):
        previous = self.get_object(request, obj.pk) if change else None
        if previous and previous.account_status != obj.account_status:
            if obj.pk == request.user.pk:
                raise PermissionDenied(
                    _("Administrators cannot approve, reject, suspend or restore their own account."))
            if obj.account_status == User.AccountStatus.APPROVED and not obj.email_verified:
                raise ValidationError(_("Verify the user's email before approving the account."))
            if obj.account_status in {User.AccountStatus.REJECTED, User.AccountStatus.SUSPENDED} and not obj.status_reason.strip():
                raise ValidationError(_("A reason is required to reject or suspend an account."))
            if obj.account_status in {User.AccountStatus.REJECTED, User.AccountStatus.SUSPENDED}:
                obj.is_active = False
            elif obj.account_status == User.AccountStatus.APPROVED:
                obj.is_active = True
                obj.status_reason = ""
        super().save_model(request, obj, form, change)

    def log_change(self, request, obj, message):
        super().log_change(request, obj, message)
        record_admin_action(request.user, "user_updated", obj, f"Updated user {obj.email}", request)

    def log_deletion(self, request, obj, object_repr):
        super().log_deletion(request, obj, object_repr)
        record_admin_action(request.user, "user_deleted", obj, f"Deleted user {obj.email}", request)

    def delete_queryset(self, request, queryset):
        deleted = list(queryset)
        super().delete_queryset(request, queryset)
        for obj in deleted:
            record_admin_action(request.user, "user_deleted", obj, f"Deleted user {obj.email}", request)


class AuditedModelAdmin(admin.ModelAdmin):
    def log_addition(self, request, obj, message):
        super().log_addition(request, obj, message)
        record_admin_action(request.user, "object_created", obj, f"Created {obj.__class__.__name__} #{obj.pk}", request)

    def log_change(self, request, obj, message):
        super().log_change(request, obj, message)
        record_admin_action(request.user, "object_updated", obj, f"Updated {obj.__class__.__name__} #{obj.pk}", request)

    def log_deletion(self, request, obj, object_repr):
        super().log_deletion(request, obj, object_repr)
        record_admin_action(request.user, "object_deleted", obj, f"Deleted {obj.__class__.__name__} #{obj.pk}", request)

    def delete_queryset(self, request, queryset):
        deleted = list(queryset)
        super().delete_queryset(request, queryset)
        for obj in deleted:
            record_admin_action(
                request.user,
                "object_deleted",
                obj,
                f"Deleted {obj.__class__.__name__} #{obj.pk}",
                request,
            )


@admin.register(Listing)
class ListingAdmin(AuditedModelAdmin):
    list_display = ("title", "seller", "category", "district", "price", "quantity", "status", "active", "verified")
    list_filter = ("category", "status", "active", "verified", "district")
    search_fields = ("title", "seller__email", "district")
    readonly_fields = (
        "seller", "title", "description", "category", "price", "quantity", "unit",
        "district", "image_url", "media_type", "pending_changes", "status",
        "pending_reason", "pending_actor", "pending_submitted_at",
        "active", "verified", "review_reason", "created_at",
    )

    def save_model(self, request, obj, form, change):
        previous = self.get_object(request, obj.pk) if change else None
        if previous and previous.status != obj.status:
            if obj.seller_id == request.user.pk:
                raise PermissionDenied(_("You cannot approve or reject your own listing."))
            if obj.status == Listing.Status.REJECTED and not obj.review_reason.strip():
                raise ValidationError(_("A reason is required to reject a listing."))
            obj.active = obj.status == Listing.Status.APPROVED
            obj.verified = obj.status == Listing.Status.APPROVED
        super().save_model(request, obj, form, change)


@admin.register(Order)
class OrderAdmin(AuditedModelAdmin):
    list_display = ("id", "listing", "buyer", "seller", "total", "status", "payment_method", "created_at")
    list_filter = ("status", "payment_method")
    search_fields = ("listing__title", "buyer__email", "seller__email")
    readonly_fields = ("listing_snapshot",)


@admin.register(VerificationDocument)
class VerificationDocumentAdmin(AuditedModelAdmin):
    list_display = ("user", "kind", "status", "submitted_at", "reviewer", "document_link")
    list_filter = ("kind", "status", "submitted_at")
    search_fields = ("user__email", "public_id")
    readonly_fields = (
        "user", "kind", "brand_name", "public_id", "resource_type", "file_format",
        "submitted_at", "status", "reviewer", "review_note", "reviewed_at",
    )

    @admin.display(description="Private document")
    def document_link(self, obj):
        from django.urls import reverse
        from django.utils.html import format_html

        url = reverse("verification_document_download", kwargs={"document_id": obj.pk})
        return format_html('<a href="{}">Open secure download</a>', url)


@admin.register(DeliveryTask)
class DeliveryTaskAdmin(AuditedModelAdmin):
    list_display = ("order", "partner", "status", "earnings", "created_at")
    list_filter = ("status",)
    search_fields = ("order__listing__title", "partner__email")
    list_editable = ("earnings",)


for model in (
    OTPChallenge,
    LoginAttempt,
    Job,
    JobApplication,
    VehicleBooking,
    Review,
    Notification,
    SellerLedger,
    BulkRequirement,
    FarmerOffer,
    BulkOrder,
    TractorEnquiry,
    EquipmentOrder,
):
    admin.site.register(model, AuditedModelAdmin)


@admin.register(Vehicle)
class VehicleAdmin(AuditedModelAdmin):
    list_display = ("vehicle_type", "registration_number", "owner", "district",
                    "status", "insurance_expiry", "puc_expiry", "active")
    list_filter = ("status", "active", "listing_type", "district")
    search_fields = ("vehicle_type", "registration_number", "owner__email")
    readonly_fields = ("status", "active", "review_reason")

    def save_model(self, request, obj, form, change):
        previous = self.get_object(request, obj.pk) if change else None
        if previous and previous.status != obj.status:
            if obj.owner_id == request.user.pk:
                raise PermissionDenied(_("You cannot approve or reject your own vehicle listing."))
            if obj.status == Vehicle.Status.REJECTED and not obj.review_reason.strip():
                raise ValidationError(_("A reason is required to reject a vehicle listing."))
            if obj.status == Vehicle.Status.APPROVED and not obj.documents_valid:
                raise ValidationError(_("Current insurance and PUC are required to approve a vehicle."))
            obj.active = obj.status == Vehicle.Status.APPROVED
        super().save_model(request, obj, form, change)


@admin.register(DriverProfile)
class DriverProfileAdmin(AuditedModelAdmin):
    list_display = ("user", "licence_number", "licence_expiry", "approved", "is_available")
    list_filter = ("approved", "is_available")
    search_fields = ("user__email", "licence_number", "service_districts")
    readonly_fields = ("approved", "review_reason")


@admin.register(DriverTrip)
class DriverTripAdmin(AuditedModelAdmin):
    list_display = ("driver", "requester", "pickup_at", "pickup_district", "status", "agreed_earnings")
    list_filter = ("status", "pickup_district")
    search_fields = ("driver__user__email", "requester__email")


@admin.register(LabProfile)
class LabProfileAdmin(AuditedModelAdmin):
    list_display = ("lab_name", "user", "registration_number", "approved")
    list_filter = ("approved",)
    search_fields = ("lab_name", "user__email", "registration_number", "service_areas")
    readonly_fields = ("approved", "review_reason")


@admin.register(LabTest)
class LabTestAdmin(AuditedModelAdmin):
    list_display = ("name", "lab", "category", "price", "active")
    list_filter = ("category", "active")
    search_fields = ("name", "lab__lab_name")
    readonly_fields = ("status", "active")


@admin.register(TractorListing)
class TractorListingAdmin(AuditedModelAdmin):
    list_display = ("brand", "model_name", "dealer", "district", "status", "active")
    list_filter = ("status", "active", "condition", "district")
    search_fields = ("brand", "model_name", "dealer__email")
    readonly_fields = ("status", "active", "review_reason")


@admin.register(EquipmentListing)
class EquipmentListingAdmin(AuditedModelAdmin):
    list_display = ("category", "brand", "model_name", "dealer", "district", "status", "active")
    list_filter = ("status", "active", "category", "listing_type", "district")
    search_fields = ("brand", "model_name", "dealer__email")
    readonly_fields = ("status", "active", "review_reason")


@admin.register(LabBooking)
class LabBookingAdmin(AuditedModelAdmin):
    list_display = ("id", "farmer", "lab", "test", "status", "payment_status", "created_at")
    list_filter = ("status", "payment_status", "payment_method")
    search_fields = ("farmer__email", "lab__lab_name", "test__name")


for model in (LabReport, ServiceArea, AreaAdminAssignment, AdminInvitation):
    admin.site.register(model, AuditedModelAdmin)


@admin.register(Payment)
class PaymentAdmin(AuditedModelAdmin):
    list_display = ("order", "amount", "status", "gateway_order_id", "gateway_payment_id", "updated_at")
    list_filter = ("status", "created_at")
    readonly_fields = tuple(field.name for field in Payment._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(LabPayment)
class LabPaymentAdmin(AuditedModelAdmin):
    list_display = ("booking", "amount", "status", "gateway_order_id", "gateway_payment_id", "updated_at")
    list_filter = ("status", "created_at")
    readonly_fields = tuple(field.name for field in LabPayment._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AdminAuditLog)
class AdminAuditLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "actor", "action", "target_type", "target_id", "summary")
    list_filter = ("action", "target_type", "created_at")
    search_fields = ("actor__email", "summary", "target_type", "target_id")
    readonly_fields = ("actor", "action", "target_type", "target_id", "summary", "details", "ip_address", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
