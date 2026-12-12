from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.utils import timezone

from .models import (
    AdminInvitation,
    BulkRequirement,
    Complaint,
    DriverTrip,
    FarmerOffer,
    Job,
    LabBooking,
    LabTest,
    Listing,
    Review,
    ServiceArea,
    Vehicle,
    VerificationDocument,
)

User = get_user_model()

ROLE_FIELDS = {
    User.Role.PHARMA: ("licence_number", "business_name"),
    User.Role.COMPANY: ("business_name",),
    User.Role.SHOPKEEPER: ("business_name",),
    User.Role.WORKER: ("skills", "daily_wage"),
    User.Role.DELIVERY: ("skills",),
    User.Role.VEHICLE: ("business_name",),
    User.Role.DRIVER: (
        "licence_number", "licence_type", "licence_expiry", "experience_years",
        "service_districts", "licence_photo_id", "licence_photo_format",
    ),
    User.Role.LAB_OWNER: (
        "lab_name", "registration_number", "lab_address", "service_areas",
        "lab_document_id", "lab_document_format",
    ),
}


class RegistrationForm(forms.Form):
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150, required=False)
    email = forms.EmailField()
    phone = forms.CharField(max_length=16)
    district = forms.CharField(max_length=80)
    pincode = forms.CharField(max_length=10, required=False)
    state = forms.CharField(max_length=80, initial="India")
    password = forms.CharField(widget=forms.PasswordInput, min_length=10)
    password_confirm = forms.CharField(widget=forms.PasswordInput, min_length=10)
    business_name = forms.CharField(max_length=160, required=False)
    licence_number = forms.CharField(max_length=100, required=False)
    skills = forms.CharField(max_length=250, required=False)
    daily_wage = forms.DecimalField(max_digits=9, decimal_places=2, min_value=0, required=False)
    licence_type = forms.CharField(max_length=80, required=False)
    licence_expiry = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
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
            "business_name", "licence_number", "skills", "daily_wage",
            "licence_type", "licence_expiry", "experience_years", "service_districts",
            "licence_photo_id", "licence_photo_format", "lab_name", "registration_number",
            "lab_address", "service_areas", "lab_document_id", "lab_document_format",
        ):
            if field not in allowed:
                del self.fields[field]
            else:
                self.fields[field].required = True

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account already uses this email.")
        return email

    def clean(self):
        cleaned = super().clean()
        if self.role == User.Role.DRIVER and cleaned.get("licence_expiry"):
            if cleaned["licence_expiry"] < timezone.localdate():
                self.add_error("licence_expiry", "The driving licence must not be expired.")
        if self.role == User.Role.DRIVER and cleaned.get("licence_photo_id") and not cleaned.get("licence_photo_format"):
            self.add_error("licence_photo_id", "Upload the licence photo.")
        if self.role == User.Role.LAB_OWNER and cleaned.get("lab_document_id") and not cleaned.get("lab_document_format"):
            self.add_error("lab_document_id", "Upload the lab accreditation document.")
        if cleaned.get("password") != cleaned.get("password_confirm"):
            self.add_error("password_confirm", "Passwords do not match.")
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
            business_name=data.get("business_name", ""),
            licence_number=data.get("licence_number", ""),
            skills=data.get("skills", ""),
            daily_wage=data.get("daily_wage"),
            is_active=False,
        )
        user.set_password(data["password"])
        user.save()
        return user


class LoginForm(forms.Form):
    email = forms.EmailField()
    password = forms.CharField(widget=forms.PasswordInput)


class ForgotPasswordForm(forms.Form):
    email = forms.EmailField()

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()


class DriverTripRequestForm(forms.ModelForm):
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
            self.fields["vehicle"].empty_label = "Select one of your vehicles (optional)"
        else:
            self.fields["vehicle"].widget = forms.HiddenInput()
            self.fields["vehicle"].queryset = Vehicle.objects.none()

    def clean_vehicle(self):
        vehicle = self.cleaned_data.get("vehicle")
        if vehicle and vehicle.owner_id != self.requester.pk:
            raise forms.ValidationError("Choose a vehicle you own.")
        return vehicle


class LabTestForm(forms.ModelForm):
    class Meta:
        model = LabTest
        fields = ["name", "category", "description", "price", "turnaround_days"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}


class LabBookingForm(forms.ModelForm):
    class Meta:
        model = LabBooking
        fields = ["sample_description", "payment_method"]
        widgets = {"sample_description": forms.TextInput(attrs={"maxlength": 300})}


class LabReportForm(forms.Form):
    public_id = forms.CharField(max_length=255)
    file_format = forms.CharField(max_length=8)


class ComplaintForm(forms.ModelForm):
    class Meta:
        model = Complaint
        fields = ["subject", "description", "district", "pincode"]
        widgets = {"description": forms.Textarea(attrs={"rows": 5})}


class ComplaintActionForm(forms.ModelForm):
    class Meta:
        model = Complaint
        fields = ["status", "resolution_note"]
        widgets = {"resolution_note": forms.Textarea(attrs={"rows": 3})}


class AdminInvitationForm(forms.Form):
    email = forms.EmailField()
    areas = forms.ModelMultipleChoiceField(queryset=ServiceArea.objects.none())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["areas"].queryset = ServiceArea.objects.order_by("district", "pincode")

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account already uses this email.")
        return email


class AdminReassignmentForm(forms.Form):
    administrator = forms.ModelChoiceField(
        queryset=User.objects.filter(role=User.Role.AREA_ADMIN, is_superuser=False).order_by("email")
    )
    areas = forms.ModelMultipleChoiceField(queryset=ServiceArea.objects.none())
    active = forms.BooleanField(required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["areas"].queryset = ServiceArea.objects.order_by("district", "pincode")


class AreaScopeForm(forms.ModelForm):
    class Meta:
        model = ServiceArea
        fields = ["district", "pincode"]

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("district") and not cleaned.get("pincode"):
            raise forms.ValidationError("Enter a district or pincode.")
        return cleaned


class PasswordSetForm(forms.Form):
    password = forms.CharField(widget=forms.PasswordInput, min_length=10)
    password_confirm = forms.CharField(widget=forms.PasswordInput, min_length=10)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("password") != cleaned.get("password_confirm"):
            self.add_error("password_confirm", "Passwords do not match.")
        elif cleaned.get("password"):
            try:
                validate_password(cleaned["password"])
            except forms.ValidationError as error:
                self.add_error("password", error)
        return cleaned


class ListingForm(forms.ModelForm):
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
            "image_url",
            "media_type",
        ]
        widgets = {"description": forms.Textarea(attrs={"rows": 4})}


class JobForm(forms.ModelForm):
    class Meta:
        model = Job
        fields = ["title", "description", "district", "daily_wage", "work_date", "workers_needed"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
            "work_date": forms.DateInput(attrs={"type": "date"}),
        }


class BulkRequirementForm(forms.ModelForm):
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
            raise forms.ValidationError("The closing date cannot be in the past.")
        return closes_on


class FarmerOfferForm(forms.ModelForm):
    class Meta:
        model = FarmerOffer
        fields = ["quantity", "unit_price", "message"]
        widgets = {"message": forms.Textarea(attrs={"rows": 3})}


class VehicleForm(forms.ModelForm):
    class Meta:
        model = Vehicle
        fields = ["vehicle_type", "registration_number", "capacity_kg", "rate_per_km", "district"]


class ProfileForm(forms.ModelForm):
    class Meta:
        model = User
        fields = [
            "first_name",
            "last_name",
            "phone",
            "district",
            "pincode",
            "state",
            "business_name",
            "licence_number",
            "skills",
            "daily_wage",
            "is_available",
        ]


class VerificationDocumentForm(forms.Form):
    kind = forms.ChoiceField(choices=VerificationDocument.Kind.choices)
    public_id = forms.CharField(max_length=255, widget=forms.HiddenInput)
    resource_type = forms.ChoiceField(
        choices=[("image", "Image"), ("raw", "Document")],
        widget=forms.HiddenInput,
    )
    file_format = forms.CharField(max_length=8, widget=forms.HiddenInput)


class ReviewForm(forms.ModelForm):
    class Meta:
        model = Review
        fields = ["rating", "comment"]
        widgets = {"rating": forms.NumberInput(attrs={"min": 1, "max": 5})}


