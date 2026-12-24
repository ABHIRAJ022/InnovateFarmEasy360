from django.db.models import Exists, OuterRef, Prefetch, Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .models import User, VerificationDocument


ROLE_REQUIRED_DOCUMENT_KINDS = {
    User.Role.SHOPKEEPER: (VerificationDocument.Kind.SHOP_LICENCE,),
    User.Role.PHARMA: (VerificationDocument.Kind.PHARMACY_LICENCE,),
    User.Role.COMPANY: (
        VerificationDocument.Kind.BUSINESS_REGISTRATION,
        VerificationDocument.Kind.GST_CERTIFICATE,
        VerificationDocument.Kind.AUTHORISATION,
    ),
    User.Role.VEHICLE: (
        VerificationDocument.Kind.VEHICLE_RC,
        VerificationDocument.Kind.VEHICLE_INSURANCE,
        VerificationDocument.Kind.VEHICLE_PUC,
    ),
    User.Role.LAB_OWNER: (VerificationDocument.Kind.ACCREDITATION,),
    User.Role.TRACTOR_DEALER: (VerificationDocument.Kind.DEALER_BRAND_AUTH,),
    User.Role.EQUIPMENT_DEALER: (VerificationDocument.Kind.BUSINESS_REGISTRATION,),
}
CONDITIONAL_GST_ROLES = {
    User.Role.SHOPKEEPER,
    User.Role.TRACTOR_DEALER,
    User.Role.EQUIPMENT_DEALER,
}
EXPIRY_REQUIRED_KINDS = {
    VerificationDocument.Kind.PHARMACY_LICENCE,
    VerificationDocument.Kind.DRIVING_LICENCE,
    VerificationDocument.Kind.VEHICLE_INSURANCE,
    VerificationDocument.Kind.VEHICLE_PUC,
}
DOCUMENT_KIND_ALIASES = {
    VerificationDocument.Kind.BUSINESS_REGISTRATION: (
        VerificationDocument.Kind.BUSINESS_REGISTRATION,
        VerificationDocument.Kind.BUSINESS,
    ),
}


def _accepted_kinds(kind):
    return DOCUMENT_KIND_ALIASES.get(kind, (kind,))


def _requirements_for(user):
    requirements = []
    for kind in ROLE_REQUIRED_DOCUMENT_KINDS.get(user.role, ()):
        if kind == VerificationDocument.Kind.DEALER_BRAND_AUTH:
            brands = [brand.strip() for brand in user.dealer_brands.split(",") if brand.strip()]
            requirements.extend((kind, brand) for brand in brands)
            if not brands:
                requirements.append((kind, "__missing_brand__"))
        else:
            requirements.append((kind, ""))
    if user.role in CONDITIONAL_GST_ROLES and user.gstin:
        requirements.append((VerificationDocument.Kind.GST_CERTIFICATE, ""))
    return requirements


def document_gate_for(user):
    choices = dict(VerificationDocument.Kind.choices)
    issues = []
    today = timezone.localdate()
    prefetched_documents = getattr(user, "_prefetched_objects_cache", {}).get(
        "verification_documents"
    )
    documents = list(prefetched_documents) if prefetched_documents is not None else list(
        user.verification_documents.filter(vehicle__isnull=True).order_by("-submitted_at")
    )
    for kind, brand_name in _requirements_for(user):
        matching = [
            document
            for document in documents
            if document.kind in _accepted_kinds(kind)
            and document.brand_name.casefold() == brand_name.casefold()
        ]
        if any(
            document.status == VerificationDocument.Status.VERIFIED
            and (
                document.expires_on is not None
                and document.expires_on >= today
                if kind in EXPIRY_REQUIRED_KINDS
                else document.expires_on is None or document.expires_on >= today
            )
            for document in matching
        ):
            continue
        latest = matching[0] if matching else None
        if latest is None:
            state = _("Missing")
        elif latest.status == VerificationDocument.Status.PENDING:
            state = _("Pending Super Admin approval")
        elif latest.status == VerificationDocument.Status.REJECTED:
            state = _("Rejected")
        elif kind in EXPIRY_REQUIRED_KINDS and not latest.expires_on:
            state = _("Expiry date missing")
        elif latest.expires_on and latest.expires_on < today:
            state = _("Expired")
        else:
            state = _("Not approved")
        issues.append(
            {
                "kind": kind,
                "label": choices[kind],
                "brand_name": brand_name,
                "state": state,
                "reason": latest.review_note if latest else "",
            }
        )
    return issues


def has_required_documents(user):
    return not document_gate_for(user)


def eligible_dealer_ids(role):
    dealers = User.objects.filter(
        role=role,
        account_status=User.AccountStatus.APPROVED,
    ).prefetch_related(
        Prefetch(
            "verification_documents",
            queryset=VerificationDocument.objects.filter(vehicle__isnull=True).order_by("-submitted_at"),
        )
    )
    return [dealer.pk for dealer in dealers if has_required_documents(dealer)]


def filter_document_eligible(queryset, owner_path):
    owner_role = f"{owner_path}__role"
    owner_id = f"{owner_path}_id"
    document_roles = tuple(ROLE_REQUIRED_DOCUMENT_KINDS)
    allowed = Q(**{f"{owner_role}__in": [role for role in User.Role.values if role not in document_roles]})
    annotations = {}
    for role, kinds in ROLE_REQUIRED_DOCUMENT_KINDS.items():
        role_allowed = Q(**{owner_role: role})
        for index, kind in enumerate(kinds):
            annotation = f"_required_{role}_{index}"
            documents = VerificationDocument.objects.filter(
                user_id=OuterRef(owner_id),
                vehicle__isnull=True,
                kind__in=_accepted_kinds(kind),
                status=VerificationDocument.Status.VERIFIED,
            )
            if kind != VerificationDocument.Kind.DEALER_BRAND_AUTH:
                documents = documents.filter(brand_name__iexact="")
            if kind in EXPIRY_REQUIRED_KINDS:
                documents = documents.filter(expires_on__gte=timezone.localdate())
            else:
                documents = documents.filter(
                    Q(expires_on__isnull=True)
                    | Q(expires_on__gte=timezone.localdate())
                )
            annotations[annotation] = Exists(documents)
            role_allowed &= Q(**{annotation: True})
        if role in CONDITIONAL_GST_ROLES:
            gst_annotation = f"_required_{role}_gst"
            gst_documents = VerificationDocument.objects.filter(
                user_id=OuterRef(owner_id),
                vehicle__isnull=True,
                kind=VerificationDocument.Kind.GST_CERTIFICATE,
                status=VerificationDocument.Status.VERIFIED,
                brand_name__iexact="",
            ).filter(
                Q(expires_on__isnull=True)
                | Q(expires_on__gte=timezone.localdate())
            )
            annotations[gst_annotation] = Exists(gst_documents)
            role_allowed &= Q(**{f"{owner_path}__gstin": ""}) | Q(
                **{gst_annotation: True}
            )
        allowed |= role_allowed
    return queryset.annotate(**annotations).filter(allowed)
