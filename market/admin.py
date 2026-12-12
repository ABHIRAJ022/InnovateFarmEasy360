from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.utils import timezone

from .models import (
    AdminAuditLog,
    AdminInvitation,
    AreaAdminAssignment,
    DeliveryTask,
    DriverProfile,
    DriverTrip,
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
    User,
    Vehicle,
    VehicleBooking,
    VerificationDocument,
)
from .services import notify
from .permissions import record_admin_action


@admin.action(description="Verify selected pharmacy licences")
def verify_licences(modeladmin, request, queryset):
    users = queryset.filter(role=User.Role.PHARMA)
    count = users.update(licence_verified=True)
    record_admin_action(request.user, "pharmacy_licences_verified", users.first(), f"Verified {count} pharmacy licences", request, {"count": count})


@admin.action(description="Approve selected listings")
def approve_listings(modeladmin, request, queryset):
    count = queryset.update(verified=True, active=True)
    record_admin_action(request.user, "listings_approved", queryset.first(), f"Approved {count} listings", request, {"count": count})


@admin.action(description="Verify selected submitted documents")
def verify_documents(modeladmin, request, queryset):
    for document in queryset.select_related("user"):
        document.status = VerificationDocument.Status.VERIFIED
        document.reviewer = request.user
        document.reviewed_at = timezone.now()
        document.save(update_fields=["status", "reviewer", "reviewed_at"])
        record_admin_action(request.user, "document_verified", document, f"Verified document #{document.pk}", request)
        if document.kind == VerificationDocument.Kind.PHARMACY_LICENCE and document.user.role == User.Role.PHARMA:
            User.objects.filter(pk=document.user_id).update(licence_verified=True)
        notify(document.user, f"Your {document.get_kind_display().lower()} was verified.")


@admin.action(description="Reject selected submitted documents")
def reject_documents(modeladmin, request, queryset):
    for document in queryset.select_related("user"):
        document.status = VerificationDocument.Status.REJECTED
        document.reviewer = request.user
        document.reviewed_at = timezone.now()
        document.save(update_fields=["status", "reviewer", "reviewed_at"])
        record_admin_action(request.user, "document_rejected", document, f"Rejected document #{document.pk}", request)
        if document.kind == VerificationDocument.Kind.PHARMACY_LICENCE and document.user.role == User.Role.PHARMA:
            User.objects.filter(pk=document.user_id).update(licence_verified=False)
        notify(document.user, f"Your {document.get_kind_display().lower()} needs attention.")

@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    ordering = ("email",)
    list_display = ("email", "first_name", "role", "district", "is_active", "licence_verified")
    list_filter = ("role", "is_active", "licence_verified", "is_staff")
    search_fields = ("email", "first_name", "last_name", "phone", "licence_number")
    actions = [verify_licences]
    readonly_fields = ("role", "is_staff", "is_superuser")
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Personal information", {"fields": ("first_name", "last_name", "phone", "district", "state")}),
        ("Marketplace profile", {"fields": ("role", "business_name", "licence_number", "licence_verified", "skills", "daily_wage", "is_available", "email_verified")}),
        ("Permissions", {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")}),
        ("Important dates", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = (
        (None, {"classes": ("wide",), "fields": ("email", "password1", "password2")}),
    )

    def log_addition(self, request, obj, message):
        super().log_addition(request, obj, message)
        record_admin_action(request.user, "user_created", obj, f"Created user {obj.email}", request)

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
    list_display = ("title", "seller", "category", "district", "price", "quantity", "active", "verified")
    list_filter = ("category", "active", "verified", "district")
    search_fields = ("title", "seller__email", "district")
    actions = [approve_listings]


@admin.register(Order)
class OrderAdmin(AuditedModelAdmin):
    list_display = ("id", "listing", "buyer", "seller", "total", "status", "payment_method", "created_at")
    list_filter = ("status", "payment_method")
    search_fields = ("listing__title", "buyer__email", "seller__email")


@admin.register(VerificationDocument)
class VerificationDocumentAdmin(AuditedModelAdmin):
    list_display = ("user", "kind", "status", "submitted_at", "reviewer", "document_link")
    list_filter = ("kind", "status", "submitted_at")
    search_fields = ("user__email", "public_id")
    readonly_fields = ("user", "kind", "public_id", "resource_type", "file_format", "submitted_at")
    actions = [verify_documents, reject_documents]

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
    Vehicle,
    VehicleBooking,
    Review,
    Notification,
    Payment,
    SellerLedger,
    BulkRequirement,
    FarmerOffer,
    BulkOrder,
):
    admin.site.register(model, AuditedModelAdmin)


@admin.register(DriverProfile)
class DriverProfileAdmin(AuditedModelAdmin):
    list_display = ("user", "licence_number", "licence_expiry", "approved", "is_available")
    list_filter = ("approved", "is_available")
    search_fields = ("user__email", "licence_number", "service_districts")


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


@admin.register(LabTest)
class LabTestAdmin(AuditedModelAdmin):
    list_display = ("name", "lab", "category", "price", "active")
    list_filter = ("category", "active")
    search_fields = ("name", "lab__lab_name")


@admin.register(LabBooking)
class LabBookingAdmin(AuditedModelAdmin):
    list_display = ("id", "farmer", "lab", "test", "status", "payment_status", "created_at")
    list_filter = ("status", "payment_status", "payment_method")
    search_fields = ("farmer__email", "lab__lab_name", "test__name")


for model in (LabPayment, LabReport, ServiceArea, AreaAdminAssignment, AdminInvitation):
    admin.site.register(model, AuditedModelAdmin)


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
