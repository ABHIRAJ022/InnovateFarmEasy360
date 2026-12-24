from urllib.parse import urlsplit

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .models import (
    BulkRequirement,
    Complaint,
    EquipmentListing,
    EquipmentOrder,
    DriverTrip,
    FarmerOffer,
    Job,
    LabBooking,
    LabTest,
    Listing,
    Review,
    ServiceArea,
    TractorEnquiry,
    TractorListing,
    Vehicle,
    VerificationDocument,
)
from .services import verify_cloudinary_media_url

User = get_user_model()

FORM_FIELD_LABELS = {
    "first_name": _("First name"),
    "last_name": _("Last name"),
    "email": _("Email address"),
    "phone": _("Phone number"),
    "address": _("Address"),
    "village": _("Village"),
    "district": _("District"),
    "pincode": _("PIN code"),
    "state": _("State"),
    "preferred_language": _("Preferred language"),
    "profile_photo_url": _("Profile photo"),
    "terms_accepted": _("I accept the terms"),
    "password": _("Password"),
    "password_confirm": _("Confirm password"),
    "business_name": _("Business name"),
    "company_logo_url": _("Business logo"),
    "business_type": _("Business type"),
    "authorised_person": _("Authorised person"),
    "gstin": _("GSTIN"),
    "dealer_brands": _("Tractor brands sold"),
    "dealer_categories": _("Equipment categories"),
    "farm_location": _("Farm location"),
    "land_area_acres": _("Land area in acres"),
    "main_crops": _("Main crops"),
    "service_area": _("Service districts"),
    "delivery_vehicle_type": _("Delivery vehicle type"),
    "delivery_vehicle_number": _("Delivery vehicle number"),
    "licence_number": _("Licence number"),
    "licence_expiry": _("Licence expiry"),
    "vehicle_type": _("Vehicle type"),
    "vehicle_number": _("Vehicle number"),
    "vehicle_capacity_kg": _("Vehicle capacity in kg"),
    "vehicle_rate_per_km": _("Rate per km"),
    "vehicle_listing_type": _("List for rent or sale"),
    "vehicle_sale_price": _("Sale price"),
    "vehicle_insurance_expiry": _("Insurance expiry"),
    "vehicle_puc_expiry": _("PUC expiry"),
    "skills": _("Skills"),
    "daily_wage": _("Daily wage"),
    "licence_type": _("Licence class"),
    "experience_years": _("Years of experience"),
    "service_districts": _("Service districts"),
    "lab_name": _("Laboratory name"),
    "registration_number": _("Accreditation number"),
    "lab_address": _("Laboratory address"),
    "service_areas": _("Service areas"),
    "pickup_at": _("Pickup time"),
    "duration_hours": _("Duration in hours"),
    "destination": _("Destination"),
    "agreed_earnings": _("Agreed earnings"),
    "vehicle": _("Vehicle"),
    "name": _("Name"),
    "category": _("Category"),
    "description": _("Description"),
    "price": _("Price"),
    "turnaround_days": _("Turnaround time in days"),
    "sample_description": _("Sample description"),
    "payment_method": _("Payment method"),
    "subject": _("Subject"),
    "resolution_note": _("Resolution note"),
    "status": _("Status"),
    "areas": _("Service areas"),
    "permissions": _("Permissions"),
    "administrator": _("Administrator"),
    "active": _("Active"),
    "reason": _("Reason"),
    "title": _("Title"),
    "image_url": _("Image"),
    "media_type": _("Media type"),
    "unit": _("Unit"),
    "work_date": _("Work date"),
    "workers_needed": _("Workers needed"),
    "target_price": _("Target price"),
    "closes_on": _("Closing date"),
    "quantity": _("Quantity"),
    "unit_price": _("Price per unit"),
    "listing_type": _("Listing type"),
    "capacity_kg": _("Capacity in kg"),
    "rate_per_km": _("Rate per km"),
    "insurance_expiry": _("Insurance expiry"),
    "puc_expiry": _("PUC expiry"),
    "photos": _("Photos"),
    "video_url": _("Video"),
    "brand": _("Brand"),
    "model_name": _("Model"),
    "horsepower": _("Horsepower (HP)"),
    "year": _("Year"),
    "condition": _("Condition"),
    "warranty_months": _("Warranty in months"),
    "stock": _("Stock"),
    "hours_run": _("Hours run"),
    "rc_document_id": _("RC document"),
    "rc_document_format": _("RC document format"),
    "rc_document_resource_type": _("RC document type"),
    "insurance_document_id": _("Insurance document"),
    "insurance_document_format": _("Insurance document format"),
    "insurance_document_resource_type": _("Insurance document type"),
    "specifications": _("Specifications"),
    "compatible_tractor_hp": _("Compatible tractor HP"),
    "deposit": _("Deposit"),
    "rental_start": _("Rental start"),
    "rental_end": _("Rental end"),
    "rating": _("Rating"),
    "comment": _("Review"),
    "ifsc_code": _("IFSC code"),
    "bank_account_name": _("Account holder name"),
    "bank_account_number": _("Bank account number"),
    "upi_id": _("UPI ID"),
    "current_password": _("Current password"),
    "old_password": _("Current password"),
    "new_password1": _("New password"),
    "new_password2": _("Confirm password"),
    "kind": _("Document type"),
    "brand_name": _("Authorised brand"),
    "public_id": _("Uploaded file"),
    "resource_type": _("File type"),
    "file_format": _("File format"),
    "request_type": _("Request type"),
    "message": _("Message"),
    "action": _("Action"),
    "quoted_price": _("Quotation price"),
    "booking_deposit": _("Booking deposit"),
    "scheduled_at": _("Test drive time"),
    "requested_areas": _("Requested districts and PIN codes"),
    "review_reason": _("Reason"),
}


class TranslatableFormMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if name in FORM_FIELD_LABELS:
                field.label = FORM_FIELD_LABELS[name]
            field.error_messages["required"] = _("This field is required.")
            if isinstance(field, forms.EmailField):
                field.error_messages["invalid"] = _("Enter a valid email address.")
        if "sale_price" in self.fields:
            self.fields["sale_price"].label = _("Sale price")
        if "is_available" in self.fields:
            self.fields["is_available"].label = _("Availability")


class TranslatablePasswordChangeForm(TranslatableFormMixin, PasswordChangeForm):
    pass


ROLE_FIELDS = {
    User.Role.FARMER: ("farm_location", "land_area_acres", "main_crops"),
    User.Role.PHARMA: ("licence_number", "licence_expiry", "business_name"),
    User.Role.COMPANY: ("business_name", "business_type", "authorised_person", "company_logo_url", "gstin"),
    User.Role.SHOPKEEPER: ("business_name", "licence_number", "gstin"),
    User.Role.WORKER: ("skills", "daily_wage", "service_area", "is_available"),
    User.Role.DELIVERY: (
        "delivery_vehicle_type", "delivery_vehicle_number", "service_area", "licence_number",
        "licence_expiry", "is_available",
    ),
    User.Role.VEHICLE: (
        "business_name", "vehicle_type", "vehicle_number", "vehicle_capacity_kg",
        "vehicle_rate_per_km", "vehicle_listing_type", "vehicle_sale_price",
        "vehicle_insurance_expiry", "vehicle_puc_expiry",
    ),
    User.Role.DRIVER: (
        "licence_number", "licence_type", "licence_expiry", "experience_years",
        "service_districts", "licence_photo_id", "licence_photo_format",
    ),
    User.Role.LAB_OWNER: (
        "lab_name", "registration_number", "lab_address", "service_areas",
        "lab_document_id", "lab_document_format",
    ),
    User.Role.TRACTOR_DEALER: (
        "business_name", "authorised_person", "gstin", "dealer_brands",
        "service_area", "company_logo_url",
    ),
    User.Role.EQUIPMENT_DEALER: (
        "business_name", "authorised_person", "gstin", "dealer_categories",
        "service_area", "company_logo_url",
    ),
}

ROLE_DOCUMENT_KINDS = {
    User.Role.FARMER: (VerificationDocument.Kind.LAND_RECORD,),
    User.Role.SHOPKEEPER: (VerificationDocument.Kind.SHOP_LICENCE, VerificationDocument.Kind.GST_CERTIFICATE),
    User.Role.PHARMA: (VerificationDocument.Kind.PHARMACY_LICENCE,),
    User.Role.COMPANY: (
        VerificationDocument.Kind.BUSINESS_REGISTRATION,
        VerificationDocument.Kind.GST_CERTIFICATE,
        VerificationDocument.Kind.AUTHORISATION,
    ),
    User.Role.DELIVERY: (
        VerificationDocument.Kind.DRIVING_LICENCE,
        VerificationDocument.Kind.VEHICLE_RC,
        VerificationDocument.Kind.VEHICLE_INSURANCE,
    ),
    User.Role.VEHICLE: (
        VerificationDocument.Kind.VEHICLE_RC,
        VerificationDocument.Kind.VEHICLE_INSURANCE,
        VerificationDocument.Kind.VEHICLE_PUC,
    ),
    User.Role.DRIVER: (VerificationDocument.Kind.DRIVING_LICENCE,),
    User.Role.LAB_OWNER: (VerificationDocument.Kind.ACCREDITATION,),
    User.Role.TRACTOR_DEALER: (
        VerificationDocument.Kind.DEALER_BRAND_AUTH,
        VerificationDocument.Kind.GST_CERTIFICATE,
    ),
    User.Role.EQUIPMENT_DEALER: (
        VerificationDocument.Kind.BUSINESS_REGISTRATION,
        VerificationDocument.Kind.GST_CERTIFICATE,
    ),
    User.Role.WORKER: (),
}


class RegistrationForm(TranslatableFormMixin, forms.Form):
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150, required=False)
    email = forms.EmailField()
    phone = forms.CharField(max_length=16)
    address = forms.CharField(max_length=300)
    village = forms.CharField(max_length=100)
    district = forms.CharField(max_length=80)
    pincode = forms.CharField(max_length=10)
    state = forms.CharField(max_length=80, initial="India")
    preferred_language = forms.ChoiceField(choices=[("en", _("English")), ("hi", _("Hindi")), ("gu", _("Gujarati"))])
    profile_photo_url = forms.URLField(required=False, widget=forms.HiddenInput)
    terms_accepted = forms.BooleanField()
    password = forms.CharField(widget=forms.PasswordInput, min_length=10)
    password_confirm = forms.CharField(widget=forms.PasswordInput, min_length=10)
    business_name = forms.CharField(max_length=160, required=False)
    company_logo_url = forms.URLField(required=False, label=_("Company logo"))
    business_type = forms.CharField(max_length=100, required=False)
    authorised_person = forms.CharField(max_length=150, required=False)
    gstin = forms.CharField(max_length=15, required=False)
    dealer_brands = forms.CharField(
        max_length=500,
        required=False,
        label=_("Tractor brands sold"),
        help_text=_("Separate brands with commas; submit an authorisation certificate for each brand."),
    )
    dealer_categories = forms.CharField(
        max_length=500,
        required=False,
        label=_("Equipment categories"),
        help_text=_("List categories such as trolleys, ploughs, rotavators, sprayers and tools."),
    )
    farm_location = forms.CharField(max_length=200, required=False)
    land_area_acres = forms.DecimalField(max_digits=10, decimal_places=2, min_value=0, required=False)
    main_crops = forms.CharField(max_length=250, required=False)
    service_area = forms.CharField(max_length=1000, required=False)
    delivery_vehicle_type = forms.CharField(max_length=80, required=False)
    delivery_vehicle_number = forms.CharField(max_length=20, required=False)
    licence_number = forms.CharField(max_length=100, required=False)
    licence_expiry = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    vehicle_type = forms.CharField(max_length=80, required=False)
    vehicle_number = forms.CharField(max_length=20, required=False)
    vehicle_capacity_kg = forms.DecimalField(max_digits=10, decimal_places=2, min_value=1, required=False)
    vehicle_rate_per_km = forms.DecimalField(max_digits=9, decimal_places=2, min_value=0, required=False)
    vehicle_listing_type = forms.ChoiceField(
        choices=[("rent", _("Rent")), ("sale", _("Sale"))],
        required=False,
    )
    vehicle_sale_price = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0.01, required=False)
    vehicle_insurance_expiry = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    vehicle_puc_expiry = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    skills = forms.CharField(max_length=250, required=False)
    daily_wage = forms.DecimalField(max_digits=9, decimal_places=2, min_value=0, required=False)
    licence_type = forms.CharField(max_length=80, required=False)
    experience_years = forms.IntegerField(min_value=0, max_value=70, required=False)
    service_districts = forms.CharField(max_length=1000, required=False)
    licence_photo_id = forms.CharField(max_length=255, required=False, widget=forms.HiddenInput)
    licence_photo_format = forms.CharField(max_length=8, required=False, widget=forms.HiddenInput)
    lab_name = forms.CharField(max_length=160, required=False)
    registration_number = forms.CharField(max_length=120, required=False)
    lab_address = forms.CharField(max_length=300, required=False)
    service_areas = forms.CharField(max_length=1000, required=False)
    lab_document_id = forms.CharField(max_length=255, required=False, widget=forms.HiddenInput)
    lab_document_format = forms.CharField(max_length=8, required=False, widget=forms.HiddenInput)

    def __init__(self, *args, role, **kwargs):
        super().__init__(*args, **kwargs)
        self.role = role
        allowed = set(ROLE_FIELDS.get(role, ()))
        for field in (
            "business_name", "business_type", "authorised_person", "gstin",
            "company_logo_url", "dealer_brands", "dealer_categories",
            "vehicle_type", "vehicle_number", "vehicle_capacity_kg",
            "vehicle_rate_per_km", "vehicle_listing_type", "vehicle_sale_price",
            "vehicle_insurance_expiry", "vehicle_puc_expiry",
            "farm_location", "land_area_acres", "main_crops", "service_area",
            "delivery_vehicle_type", "delivery_vehicle_number",
            "licence_number", "licence_expiry", "skills", "daily_wage",
            "licence_type", "experience_years", "service_districts",
            "licence_photo_id", "licence_photo_format", "lab_name", "registration_number",
            "lab_address", "service_areas", "lab_document_id", "lab_document_format",
        ):
            if field not in allowed:
                del self.fields[field]
            else:
                self.fields[field].required = field not in {
                    "licence_number", "licence_expiry", "gstin", "company_logo_url", "vehicle_sale_price",
                }
        if role == User.Role.TRACTOR_DEALER:
            self.fields["business_name"].label = _("Dealership name")
            self.fields["address"].label = _("Showroom address")
        elif role == User.Role.EQUIPMENT_DEALER:
            self.fields["address"].label = _("Shop address")

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(_("An account already uses this email."))
        return email

    def clean_dealer_brands(self):
        value = self.cleaned_data.get("dealer_brands", "")
        brands = list(dict.fromkeys(brand.strip() for brand in value.split(",") if brand.strip()))
        if self.role == User.Role.TRACTOR_DEALER and not brands:
            raise forms.ValidationError(_("List at least one tractor brand you are authorised to sell."))
        return ", ".join(brands)

    def clean_dealer_categories(self):
        value = self.cleaned_data.get("dealer_categories", "")
        categories = list(dict.fromkeys(category.strip() for category in value.split(",") if category.strip()))
        if self.role == User.Role.EQUIPMENT_DEALER and not categories:
            raise forms.ValidationError(_("List at least one equipment category."))
        return ", ".join(categories)

    def clean_company_logo_url(self):
        logo_url = self.cleaned_data.get("company_logo_url", "").strip()
        if self.role in {User.Role.TRACTOR_DEALER, User.Role.EQUIPMENT_DEALER} and logo_url:
            raise forms.ValidationError(_("Add your dealership logo from your profile after approval."))
        return logo_url

    def clean(self):
        cleaned = super().clean()
        if self.role in {User.Role.DRIVER, User.Role.PHARMA, User.Role.DELIVERY} and cleaned.get("licence_expiry"):
            if cleaned["licence_expiry"] < timezone.localdate():
                self.add_error("licence_expiry", _("The licence must not be expired."))
        if self.role == User.Role.VEHICLE:
            for field in ("vehicle_insurance_expiry", "vehicle_puc_expiry"):
                if cleaned.get(field) and cleaned[field] < timezone.localdate():
                    self.add_error(field, _("This document must not be expired."))
            if (
                cleaned.get("vehicle_listing_type") == "sale"
                and not cleaned.get("vehicle_sale_price")
            ):
                self.add_error("vehicle_sale_price", _("Enter an asking price for vehicles listed for sale."))
        if self.role == User.Role.DRIVER and cleaned.get("licence_photo_id") and not cleaned.get("licence_photo_format"):
            self.add_error("licence_photo_id", _("Upload the licence photo."))
        if self.role == User.Role.LAB_OWNER and cleaned.get("lab_document_id") and not cleaned.get("lab_document_format"):
            self.add_error("lab_document_id", _("Upload the lab accreditation document."))
        if cleaned.get("password") != cleaned.get("password_confirm"):
            self.add_error("password_confirm", _("Passwords do not match."))
        elif cleaned.get("password"):
            candidate = User(
                email=cleaned.get("email", ""),
                first_name=cleaned.get("first_name", ""),
                last_name=cleaned.get("last_name", ""),
            )
            try:
                validate_password(cleaned["password"], candidate)
            except forms.ValidationError as error:
                self.add_error("password", error)
        return cleaned

    def save(self, role):
        data = self.cleaned_data
        user = User(
            email=data["email"],
            role=role,
            first_name=data["first_name"],
            last_name=data["last_name"],
            phone=data["phone"],
            district=data["district"],
            pincode=data.get("pincode", ""),
            state=data["state"],
            address=data["address"],
            village=data["village"],
            preferred_language=data["preferred_language"],
            profile_photo_url=data.get("profile_photo_url", ""),
            terms_accepted_at=timezone.now(),
            account_status=User.AccountStatus.PENDING,
            business_name=data.get("business_name", ""),
            company_logo_url=data.get("company_logo_url", ""),
            business_type=data.get("business_type", ""),
            authorised_person=data.get("authorised_person", ""),
            gstin=data.get("gstin", "").upper(),
            dealer_brands=data.get("dealer_brands", ""),
            dealer_categories=data.get("dealer_categories", ""),
            farm_location=data.get("farm_location", ""),
            land_area_acres=data.get("land_area_acres"),
            main_crops=data.get("main_crops", ""),
            service_area=data.get("service_area", ""),
            delivery_vehicle_type=data.get("delivery_vehicle_type", ""),
            delivery_vehicle_number=data.get("delivery_vehicle_number", ""),
            licence_number=data.get("licence_number", ""),
            licence_expiry=data.get("licence_expiry"),
            skills=data.get("skills", ""),
            daily_wage=data.get("daily_wage"),
            is_active=False,
        )
        user.set_password(data["password"])
        user.save()
        return user


class LoginForm(TranslatableFormMixin, forms.Form):
    email = forms.EmailField()
    password = forms.CharField(widget=forms.PasswordInput)


class ForgotPasswordForm(TranslatableFormMixin, forms.Form):
    email = forms.EmailField()

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()


class DriverTripRequestForm(TranslatableFormMixin, forms.ModelForm):
    class Meta:
        model = DriverTrip
        fields = ["pickup_at", "duration_hours", "pickup_district", "destination", "agreed_earnings", "vehicle"]
        widgets = {
            "pickup_at": forms.DateTimeInput(attrs={"type": "datetime-local"}),
            "duration_hours": forms.NumberInput(attrs={"min": "0.25", "step": "0.25"}),
        }

    def __init__(self, *args, requester, **kwargs):
        super().__init__(*args, **kwargs)
        self.requester = requester
        self.fields["vehicle"].required = False
        if requester.role == User.Role.VEHICLE:
            self.fields["vehicle"].queryset = Vehicle.objects.filter(owner=requester, active=True)
            self.fields["vehicle"].empty_label = _("Select one of your vehicles (optional)")
        else:
            self.fields["vehicle"].widget = forms.HiddenInput()
            self.fields["vehicle"].queryset = Vehicle.objects.none()

    def clean_vehicle(self):
        vehicle = self.cleaned_data.get("vehicle")
        if vehicle and vehicle.owner_id != self.requester.pk:
            raise forms.ValidationError(_("Choose a vehicle you own."))
        return vehicle


class LabTestForm(TranslatableFormMixin, forms.ModelForm):
    class Meta:
        model = LabTest
        fields = ["name", "category", "description", "price", "turnaround_days"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}


class LabBookingForm(TranslatableFormMixin, forms.ModelForm):
    class Meta:
        model = LabBooking
        fields = ["sample_description", "payment_method"]
        widgets = {"sample_description": forms.TextInput(attrs={"maxlength": 300})}


class LabReportForm(TranslatableFormMixin, forms.Form):
    public_id = forms.CharField(max_length=255)
    file_format = forms.CharField(max_length=8)


class ComplaintForm(TranslatableFormMixin, forms.ModelForm):
    class Meta:
        model = Complaint
        fields = ["subject", "description", "district", "pincode"]
        widgets = {"description": forms.Textarea(attrs={"rows": 5})}


class ComplaintActionForm(TranslatableFormMixin, forms.ModelForm):
    class Meta:
        model = Complaint
        fields = ["status", "resolution_note"]
        widgets = {"resolution_note": forms.Textarea(attrs={"rows": 3})}


class AdminInvitationForm(TranslatableFormMixin, forms.Form):
    permission_choices = [
        ("users", _("Review users")),
        ("documents", _("Review documents")),
        ("listings", _("Review listings and videos")),
        ("professionals", _("Approve driver and lab profiles")),
        ("complaints", _("Handle complaints")),
        ("orders", _("Monitor orders")),
        ("videos", _("Approve videos")),
    ]
    email = forms.EmailField()
    areas = forms.ModelMultipleChoiceField(queryset=ServiceArea.objects.none())
    permissions = forms.MultipleChoiceField(
        choices=permission_choices,
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["areas"].queryset = ServiceArea.objects.order_by("district", "pincode")

    def clean_permissions(self):
        return self.cleaned_data.get("permissions", [])

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(_("An account already uses this email."))
        return email


class AdminReassignmentForm(TranslatableFormMixin, forms.Form):
    administrator = forms.ModelChoiceField(
        queryset=User.objects.filter(role=User.Role.AREA_ADMIN, is_superuser=False).order_by("email")
    )
    areas = forms.ModelMultipleChoiceField(queryset=ServiceArea.objects.none())
    permissions = forms.MultipleChoiceField(
        choices=AdminInvitationForm.permission_choices,
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    active = forms.BooleanField(required=False)
    reason = forms.CharField(max_length=500, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["areas"].queryset = ServiceArea.objects.order_by("district", "pincode")

    def clean_permissions(self):
        return self.cleaned_data.get("permissions", [])


class AreaAdminApplicationForm(TranslatableFormMixin, forms.Form):
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150, required=False)
    email = forms.EmailField()
    phone = forms.CharField(max_length=16)
    preferred_language = forms.ChoiceField(
        choices=[("en", _("English")), ("hi", _("Hindi")), ("gu", _("Gujarati"))]
    )
    requested_areas = forms.CharField(
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 5}),
        help_text=_("Enter one district or PIN code per line. You may write a district and PIN code separated by a comma."),
    )
    password = forms.CharField(widget=forms.PasswordInput, min_length=10)
    password_confirm = forms.CharField(widget=forms.PasswordInput, min_length=10)

    def clean_requested_areas(self):
        requested = []
        seen = set()
        for line in self.cleaned_data["requested_areas"].splitlines():
            parts = [part.strip() for part in line.split(",")]
            if len(parts) == 1:
                district, pincode = parts[0], ""
            elif len(parts) == 2:
                district, pincode = parts
            else:
                raise forms.ValidationError(
                    _("Use one district or PIN code per line, optionally separated by a comma."))
            if not district and not pincode:
                continue
            if district and len(district) > 80:
                raise forms.ValidationError(_("District names must be 80 characters or fewer."))
            if pincode and (not pincode.isdigit() or len(pincode) != 6):
                raise forms.ValidationError(_("Enter a valid six-digit PIN code."))
            key = (district.casefold(), pincode)
            if key not in seen:
                seen.add(key)
                requested.append({"district": district, "pincode": pincode})
        if not requested:
            raise forms.ValidationError(_("Enter at least one requested district or PIN code."))
        return requested

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("password") != cleaned.get("password_confirm"):
            self.add_error("password_confirm", _("Passwords do not match."))
        elif cleaned.get("password"):
            candidate = User(email=cleaned.get("email", ""), first_name=cleaned.get("first_name", ""))
            try:
                validate_password(cleaned["password"], candidate)
            except forms.ValidationError as error:
                self.add_error("password", error)
        return cleaned


class AreaAdminApplicationReviewForm(TranslatableFormMixin, forms.Form):
    action = forms.ChoiceField(
        choices=[("approve", _("Approve")), ("reject", _("Reject"))]
    )
    areas = forms.ModelMultipleChoiceField(
        queryset=ServiceArea.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    permissions = forms.MultipleChoiceField(
        choices=AdminInvitationForm.permission_choices,
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    reason = forms.CharField(max_length=500, required=False, widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["areas"].queryset = ServiceArea.objects.order_by("district", "pincode")
        self.fields["areas"].label = _("Final service areas")

    def clean(self):
        cleaned = super().clean()
        cleaned["permissions"] = cleaned.get("permissions", [])
        if cleaned.get("action") == "approve" and not cleaned.get("areas"):
            self.add_error("areas", _("Select at least one final service area to approve this application."))
        if cleaned.get("action") == "reject" and not cleaned.get("reason", "").strip():
            self.add_error("reason", _("A reason is required to reject an application."))
        return cleaned


class AdminReviewForm(TranslatableFormMixin, forms.Form):
    action = forms.ChoiceField(
        choices=[
            ("approve", _("Approve")),
            ("reject", _("Reject")),
            ("suspend", _("Suspend")),
            ("restore", _("Restore")),
        ]
    )
    expected_status = forms.CharField(max_length=12, required=False, widget=forms.HiddenInput)
    reason = forms.CharField(max_length=500, required=False, widget=forms.Textarea(attrs={"rows": 3}))

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("action") in {"reject", "suspend"} and not cleaned.get("reason", "").strip():
            self.add_error("reason", _("A reason is required for this decision."))
        if cleaned.get("action") == "revoke" and not cleaned.get("reason", "").strip():
            self.add_error("reason", _("A reason is required to revoke document approval."))
        return cleaned


class AreaScopeForm(TranslatableFormMixin, forms.ModelForm):
    class Meta:
        model = ServiceArea
        fields = ["district", "pincode"]

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("district") and not cleaned.get("pincode"):
            raise forms.ValidationError(_("Enter a district or pincode."))
        return cleaned


class PasswordSetForm(TranslatableFormMixin, forms.Form):
    password = forms.CharField(widget=forms.PasswordInput, min_length=10)
    password_confirm = forms.CharField(widget=forms.PasswordInput, min_length=10)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("password") != cleaned.get("password_confirm"):
            self.add_error("password_confirm", _("Passwords do not match."))
        elif cleaned.get("password"):
            try:
                validate_password(cleaned["password"])
            except forms.ValidationError as error:
                self.add_error("password", error)
        return cleaned


class ListingForm(TranslatableFormMixin, forms.ModelForm):
    class Meta:
        model = Listing
        fields = [
            "title",
            "description",
            "category",
            "price",
            "quantity",
            "unit",
            "district",
        ]
        widgets = {"description": forms.Textarea(attrs={"rows": 4})}


class ListingRevisionForm(TranslatableFormMixin, forms.ModelForm):
    class Meta:
        model = Listing
        fields = [
            "title",
            "description",
            "category",
            "price",
            "unit",
            "district",
        ]
        widgets = {"description": forms.Textarea(attrs={"rows": 4})}


class AdminListingRevisionForm(ListingRevisionForm):
    reason = forms.CharField(
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 3}),
    )


class JobForm(TranslatableFormMixin, forms.ModelForm):
    class Meta:
        model = Job
        fields = ["title", "description", "district", "daily_wage", "work_date", "workers_needed"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
            "work_date": forms.DateInput(attrs={"type": "date"}),
        }


class BulkRequirementForm(TranslatableFormMixin, forms.ModelForm):
    class Meta:
        model = BulkRequirement
        fields = ["title", "description", "category", "quantity", "unit", "district", "target_price", "closes_on"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
            "closes_on": forms.DateInput(attrs={"type": "date"}),
        }

    def clean_closes_on(self):
        closes_on = self.cleaned_data["closes_on"]
        if closes_on < timezone.localdate():
            raise forms.ValidationError(_("The closing date cannot be in the past."))
        return closes_on


class FarmerOfferForm(TranslatableFormMixin, forms.ModelForm):
    class Meta:
        model = FarmerOffer
        fields = ["quantity", "unit_price", "message"]
        widgets = {"message": forms.Textarea(attrs={"rows": 3})}


class VehicleForm(TranslatableFormMixin, forms.ModelForm):
    class Meta:
        model = Vehicle
        fields = [
            "vehicle_type", "registration_number", "capacity_kg", "rate_per_km",
            "district", "listing_type", "sale_price", "rc_document_id",
            "insurance_expiry", "insurance_document_id", "puc_expiry", "photos", "video_url",
        ]
        widgets = {
            "photos": forms.HiddenInput(),
            "video_url": forms.HiddenInput(),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["registration_number"].label = _("Registration number")
        self.fields["insurance_expiry"].required = True
        self.fields["puc_expiry"].required = True

    def clean(self):
        cleaned = super().clean()
        for field in ("insurance_expiry", "puc_expiry"):
            if cleaned.get(field) and cleaned[field] < timezone.localdate():
                self.add_error(field, _("This document must not be expired."))
        photos = cleaned.get("photos") or []
        video_url = cleaned.get("video_url", "")
        if not isinstance(photos, list) or len(photos) > 5:
            self.add_error("photos", _("Upload up to five photos."))
        elif self.user:
            folder = f"innovatefarm/{self.user.pk}/dealer-media"
            for photo in photos:
                if not isinstance(photo, str):
                    self.add_error("photos", _("Listing photos must be secure image URLs."))
                    break
                try:
                    verify_cloudinary_media_url(self.user, photo, "image", folder)
                except ValidationError as error:
                    self.add_error("photos", error)
                    break
            if video_url:
                try:
                    verify_cloudinary_media_url(self.user, video_url, "video", folder)
                except ValidationError as error:
                    self.add_error("video_url", error)
        if cleaned.get("listing_type") == Vehicle.ListingType.SALE and not cleaned.get("sale_price"):
            self.add_error("sale_price", _("Enter an asking price for vehicles listed for sale."))
        return cleaned


class ProfileForm(TranslatableFormMixin, forms.ModelForm):
    class Meta:
        model = User
        fields = [
            "first_name",
            "last_name",
            "phone",
            "address",
            "village",
            "district",
            "pincode",
            "state",
            "preferred_language",
            "profile_photo_url",
            "business_name",
            "company_logo_url",
            "dealer_brands",
            "dealer_categories",
            "business_type",
            "authorised_person",
            "gstin",
            "farm_location",
            "land_area_acres",
            "main_crops",
            "service_area",
            "delivery_vehicle_type",
            "delivery_vehicle_number",
            "licence_number",
            "licence_expiry",
            "skills",
            "daily_wage",
            "is_available",
        ]
        widgets = {"profile_photo_url": forms.HiddenInput}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        common_fields = {
            "first_name", "last_name", "phone", "address", "village",
            "district", "pincode", "state", "preferred_language", "profile_photo_url",
        }
        allowed = common_fields | set(ROLE_FIELDS.get(self.instance.role, ()))
        if self.instance.role in {
            User.Role.PHARMA,
            User.Role.DELIVERY,
            User.Role.DRIVER,
        }:
            allowed.discard("licence_expiry")
        for field in tuple(self.fields):
            if field not in allowed:
                del self.fields[field]
        if "company_logo_url" in self.fields:
            self.fields["company_logo_url"].widget = forms.HiddenInput()
        if self.instance.role == User.Role.TRACTOR_DEALER:
            self.fields["business_name"].label = _("Dealership name")
            self.fields["address"].label = _("Showroom address")
        elif self.instance.role == User.Role.EQUIPMENT_DEALER:
            self.fields["address"].label = _("Shop address")
        if "licence_expiry" in self.fields:
            self.fields["licence_expiry"].widget = forms.DateInput(attrs={"type": "date"})

    def clean_company_logo_url(self):
        logo_url = self.cleaned_data.get("company_logo_url", "").strip()
        if not logo_url or logo_url == self.instance.company_logo_url:
            return logo_url
        try:
            return verify_cloudinary_media_url(
                self.instance,
                logo_url,
                "image",
                f"innovatefarm/{self.instance.pk}/dealer-media",
            )
        except ValidationError as error:
            raise forms.ValidationError(
                _("Upload the business logo to your secure Cloudinary media folder.")) from error


class PayoutDetailsForm(TranslatableFormMixin, forms.Form):
    current_password = forms.CharField(widget=forms.PasswordInput)
    bank_account_name = forms.CharField(max_length=150, required=False)
    bank_account_number = forms.CharField(max_length=34, required=False, widget=forms.PasswordInput)
    ifsc_code = forms.CharField(max_length=11, required=False, min_length=11)
    upi_id = forms.CharField(max_length=100, required=False, widget=forms.PasswordInput)

    def clean_bank_account_number(self):
        account_number = self.cleaned_data["bank_account_number"].strip()
        if account_number and (not account_number.isdigit() or not 9 <= len(account_number) <= 18):
            raise forms.ValidationError(_("Enter a valid bank account number."))
        return account_number

    def clean_ifsc_code(self):
        ifsc = self.cleaned_data["ifsc_code"].strip().upper()
        if ifsc and (len(ifsc) != 11 or ifsc[4] != "0" or not ifsc[:4].isalpha() or not ifsc[5:].isalnum()):
            raise forms.ValidationError(_("Enter a valid 11-character IFSC code."))
        return ifsc

    def clean_upi_id(self):
        upi_id = self.cleaned_data["upi_id"].strip()
        if upi_id and ("@" not in upi_id or len(upi_id) > 100):
            raise forms.ValidationError(_("Enter a valid UPI ID."))
        return upi_id

    def clean(self):
        cleaned = super().clean()
        has_bank_value = any(
            cleaned.get(field) for field in ("bank_account_name", "bank_account_number", "ifsc_code")
        )
        if has_bank_value and not all(
            cleaned.get(field) for field in ("bank_account_name", "bank_account_number", "ifsc_code")
        ):
            raise forms.ValidationError(_("Provide the account holder, account number and IFSC together."))
        if not has_bank_value and not cleaned.get("upi_id"):
            raise forms.ValidationError(_("Provide complete bank details or a UPI ID."))
        return cleaned


class VerificationDocumentForm(TranslatableFormMixin, forms.Form):
    kind = forms.ChoiceField(choices=())
    brand_name = forms.CharField(max_length=100, required=False)
    vehicle = forms.ModelChoiceField(queryset=Vehicle.objects.none(), required=False)
    expires_on = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    public_id = forms.CharField(max_length=255, widget=forms.HiddenInput)
    resource_type = forms.ChoiceField(
        choices=[("image", _("Image")), ("raw", _("Document"))],
        widget=forms.HiddenInput,
    )
    file_format = forms.CharField(max_length=8, widget=forms.HiddenInput)

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        allowed_kinds = ROLE_DOCUMENT_KINDS.get(user.role, ()) if user else ()
        if user and user.role in {User.Role.SHOPKEEPER, User.Role.TRACTOR_DEALER, User.Role.EQUIPMENT_DEALER} and not user.gstin:
            allowed_kinds = tuple(
                kind for kind in allowed_kinds
                if kind != VerificationDocument.Kind.GST_CERTIFICATE
            )
        if user and user.role == User.Role.DELIVERY and not (
            user.delivery_vehicle_type or user.delivery_vehicle_number
        ):
            allowed_kinds = tuple(
                kind for kind in allowed_kinds
                if kind not in {
                    VerificationDocument.Kind.VEHICLE_RC,
                    VerificationDocument.Kind.VEHICLE_INSURANCE,
                }
            )
        labels = dict(VerificationDocument.Kind.choices)
        self.fields["kind"].choices = [(kind, labels[kind]) for kind in allowed_kinds]
        if user and user.role == User.Role.VEHICLE:
            self.fields["vehicle"].queryset = Vehicle.objects.filter(owner=user).order_by("registration_number")
        else:
            del self.fields["vehicle"]
        if not (user and user.role == User.Role.TRACTOR_DEALER):
            del self.fields["brand_name"]

    def clean(self):
        cleaned = super().clean()
        kind = cleaned.get("kind")
        expiry_required = {
            VerificationDocument.Kind.PHARMACY_LICENCE,
            VerificationDocument.Kind.DRIVING_LICENCE,
            VerificationDocument.Kind.VEHICLE_INSURANCE,
            VerificationDocument.Kind.VEHICLE_PUC,
        }
        expires_on = cleaned.get("expires_on")
        if kind in expiry_required and not expires_on:
            self.add_error("expires_on", _("Enter the document expiry date."))
        elif expires_on and expires_on < timezone.localdate():
            self.add_error("expires_on", _("This document must not be expired."))
        if (
            self.user
            and self.user.role == User.Role.TRACTOR_DEALER
            and cleaned.get("kind") == VerificationDocument.Kind.DEALER_BRAND_AUTH
        ):
            brand = cleaned.get("brand_name", "").strip()
            authorised_brands = {
                item.strip().casefold()
                for item in self.user.dealer_brands.split(",")
                if item.strip()
            }
            if brand.casefold() not in authorised_brands:
                self.add_error("brand_name", _("Choose a brand listed on your dealer profile."))
            cleaned["brand_name"] = brand
        return cleaned


class DealerPhotoFormMixin:
    def __init__(self, *args, dealer, **kwargs):
        super().__init__(*args, **kwargs)
        self.dealer = dealer
        self.fields["photos"].widget = forms.HiddenInput()
        self.fields["photos"].required = False

    def clean_district(self):
        district = self.cleaned_data["district"].strip()
        service_districts = {
            area.strip().casefold(): area.strip()
            for area in self.dealer.service_area.split(",")
            if area.strip()
        }
        if district.casefold() not in service_districts:
            raise forms.ValidationError(_("Choose a district listed in your dealer service areas."))
        return service_districts[district.casefold()]

    def clean_photos(self):
        photos = self.cleaned_data.get("photos") or []
        if not photos:
            raise forms.ValidationError(_("Upload at least one listing photo."))
        if not isinstance(photos, list) or len(photos) > 8:
            raise forms.ValidationError(_("Upload up to eight listing photos."))
        expected_folder = f"/innovatefarm/{self.dealer.pk}/dealer-media/"
        for photo in photos:
            if not isinstance(photo, str):
                raise forms.ValidationError(_("Listing photos must be secure image URLs."))
            parsed = urlsplit(photo)
            if (
                parsed.scheme != "https"
                or parsed.hostname != "res.cloudinary.com"
                or expected_folder not in parsed.path
            ):
                raise forms.ValidationError(_("Use photos uploaded to your secure dealer media folder."))
            verify_cloudinary_media_url(
                self.dealer,
                photo,
                "image",
                f"innovatefarm/{self.dealer.pk}/dealer-media",
            )
        return photos


class TractorListingForm(TranslatableFormMixin, DealerPhotoFormMixin, forms.ModelForm):
    class Meta:
        model = TractorListing
        fields = [
            "brand", "model_name", "horsepower", "year", "condition", "price",
            "warranty_months", "stock", "hours_run", "photos", "video_url",
            "district", "rc_document_id", "rc_document_format",
            "rc_document_resource_type", "insurance_document_id",
            "insurance_document_format", "insurance_document_resource_type",
        ]
        widgets = {
            "photos": forms.HiddenInput(),
            "video_url": forms.HiddenInput(),
            "rc_document_id": forms.HiddenInput(),
            "rc_document_format": forms.HiddenInput(),
            "rc_document_resource_type": forms.HiddenInput(),
            "insurance_document_id": forms.HiddenInput(),
            "insurance_document_format": forms.HiddenInput(),
            "insurance_document_resource_type": forms.HiddenInput(),
        }

    def clean_brand(self):
        brand = self.cleaned_data["brand"].strip()
        authorized = {
            item.strip().casefold()
            for item in self.dealer.dealer_brands.split(",")
            if item.strip()
        }
        if brand.casefold() not in authorized:
            raise forms.ValidationError(_("Only list brands on your dealer profile."))
        return brand

    def clean_video_url(self):
        video_url = self.cleaned_data.get("video_url", "")
        if video_url:
            parsed = urlsplit(video_url)
            expected_folder = f"/innovatefarm/{self.dealer.pk}/dealer-media/"
            if (
                parsed.scheme != "https"
                or parsed.hostname != "res.cloudinary.com"
                or expected_folder not in parsed.path
            ):
                raise forms.ValidationError(_("Upload the tractor video to your secure dealer media folder."))
            verify_cloudinary_media_url(
                self.dealer,
                video_url,
                "video",
                f"innovatefarm/{self.dealer.pk}/dealer-media",
            )
        return video_url

    def clean_year(self):
        year = self.cleaned_data["year"]
        if year > timezone.localdate().year + 1:
            raise forms.ValidationError(_("Enter a valid manufacturing year."))
        return year

    def clean(self):
        cleaned = super().clean()
        condition = cleaned.get("condition")
        if condition == TractorListing.Condition.USED:
            for field in (
                "hours_run", "rc_document_id", "rc_document_format",
                "rc_document_resource_type", "insurance_document_id",
                "insurance_document_format", "insurance_document_resource_type",
            ):
                if not cleaned.get(field):
                    self.add_error(field, _("Required for used tractors."))
        elif condition == TractorListing.Condition.NEW:
            cleaned["hours_run"] = None
            cleaned["rc_document_id"] = ""
            cleaned["rc_document_format"] = ""
            cleaned["rc_document_resource_type"] = "raw"
            cleaned["insurance_document_id"] = ""
            cleaned["insurance_document_format"] = ""
            cleaned["insurance_document_resource_type"] = "raw"
        return cleaned


class EquipmentListingForm(TranslatableFormMixin, DealerPhotoFormMixin, forms.ModelForm):
    class Meta:
        model = EquipmentListing
        fields = [
            "category", "brand", "model_name", "specifications",
            "compatible_tractor_hp", "listing_type", "price", "deposit",
            "stock", "photos", "district",
        ]
        widgets = {
            "photos": forms.HiddenInput(),
            "specifications": forms.Textarea(attrs={"rows": 4}),
        }


class EquipmentOrderForm(TranslatableFormMixin, forms.ModelForm):
    class Meta:
        model = EquipmentOrder
        fields = ["quantity", "rental_start", "rental_end"]
        widgets = {
            "rental_start": forms.DateTimeInput(attrs={"type": "datetime-local"}),
            "rental_end": forms.DateTimeInput(attrs={"type": "datetime-local"}),
        }

    def __init__(self, *args, listing, **kwargs):
        super().__init__(*args, **kwargs)
        self.listing = listing
        renting = listing.listing_type == EquipmentListing.ListingType.RENT
        self.fields["rental_start"].required = renting
        self.fields["rental_end"].required = renting
        if not renting:
            self.fields["rental_start"].widget = forms.HiddenInput()
            self.fields["rental_end"].widget = forms.HiddenInput()

    def clean(self):
        cleaned = super().clean()
        start = cleaned.get("rental_start")
        end = cleaned.get("rental_end")
        if self.listing.listing_type == EquipmentListing.ListingType.RENT:
            if start and end and end <= start:
                self.add_error("rental_end", _("Rental end must be after its start."))
            if start and start <= timezone.now():
                self.add_error("rental_start", _("Rental start must be in the future."))
        else:
            cleaned["rental_start"] = None
            cleaned["rental_end"] = None
        return cleaned


class TractorEnquiryForm(TranslatableFormMixin, forms.Form):
    request_type = forms.ChoiceField(choices=TractorEnquiry.RequestType.choices)
    message = forms.CharField(max_length=1000, required=False, widget=forms.Textarea(attrs={"rows": 3}))


class TractorEnquiryActionForm(TranslatableFormMixin, forms.Form):
    action = forms.ChoiceField(
        choices=[
            ("accept", _("Accept")),
            ("reject", _("Reject")),
            ("quote", _("Send quotation")),
            ("schedule", _("Schedule test drive")),
            ("book", _("Accept quotation and book")),
            ("record_deposit", _("Record booking deposit")),
            ("sold", _("Record sale")),
        ]
    )
    reason = forms.CharField(max_length=500, required=False)
    quoted_price = forms.DecimalField(max_digits=12, decimal_places=2, min_value=1, required=False)
    booking_deposit = forms.DecimalField(max_digits=12, decimal_places=2, min_value=1, required=False)
    scheduled_at = forms.DateTimeField(
        required=False,
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
    )


class EquipmentOrderActionForm(TranslatableFormMixin, forms.Form):
    action = forms.ChoiceField(choices=[
        ("accept", _("Accept")),
        ("reject", _("Reject")),
        ("delivered", _("Mark delivered")),
        ("returned", _("Record return")),
        ("cancel", _("Cancel request")),
    ])
    reason = forms.CharField(max_length=500, required=False)


class DealerStockForm(TranslatableFormMixin, forms.Form):
    stock = forms.IntegerField(min_value=0, max_value=32767)


class ReviewForm(TranslatableFormMixin, forms.ModelForm):
    class Meta:
        model = Review
        fields = ["rating", "comment"]
        widgets = {"rating": forms.NumberInput(attrs={"min": 1, "max": 5})}
