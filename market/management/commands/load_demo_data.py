import os
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from market.models import (
    DeliveryTask,
    BulkRequirement,
    DriverProfile,
    FarmerOffer,
    Job,
    JobApplication,
    LabProfile,
    Listing,
    Order,
    SellerLedger,
    User,
    Vehicle,
    VehicleBooking,
)
from market.services import create_order


class Command(BaseCommand):
    help = "Create idempotent demo accounts and marketplace data for local development."

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("Demo data is disabled when DEBUG=False.")

        password = os.getenv("DEMO_PASSWORD", "InnovateFarmEasy360Demo1!")
        demo = {}
        data = [
            (User.Role.FARMER, "farmer@example.test", "Asha", "Patel"),
            (User.Role.SHOPKEEPER, "shopkeeper@example.test", "Ravi", "Shah"),
            (User.Role.PHARMA, "pharma@example.test", "Meera", "Joshi"),
            (User.Role.COMPANY, "company@example.test", "Kisan", "Mills"),
            (User.Role.WORKER, "worker@example.test", "Sita", "Devi"),
            (User.Role.DELIVERY, "delivery@example.test", "Arjun", "Singh"),
            (User.Role.VEHICLE, "vehicle@example.test", "Imran", "Khan"),
            (User.Role.DRIVER, "driver@example.test", "Nikhil", "Patel"),
            (User.Role.LAB_OWNER, "lab@example.test", "Anita", "Desai"),
        ]
        for role, email, first_name, last_name in data:
            user, created = User.objects.get_or_create(
                email=email,
                defaults={
                    "role": role,
                    "first_name": first_name,
                    "last_name": last_name,
                    "phone": "+919876543210",
                    "district": "Ahmedabad",
                    "pincode": "380001",
                    "state": "Gujarat",
                    "is_active": True,
                    "email_verified": True,
                    "business_name": "Green Valley" if role in {User.Role.SHOPKEEPER, User.Role.PHARMA} else "",
                    "licence_number": (
                        "DEMO-PHARMA-001" if role == User.Role.PHARMA
                        else "DEMO-DRIVER-001" if role == User.Role.DRIVER
                        else ""
                    ),
                    "licence_verified": role == User.Role.PHARMA,
                    "skills": "Harvesting, irrigation" if role == User.Role.WORKER else "",
                    "daily_wage": Decimal("650") if role == User.Role.WORKER else None,
                },
            )
            if created:
                user.set_password(password)
                user.save(update_fields=["password"])
            elif user.role != role:
                raise CommandError(f"{email} already exists with a different role.")
            demo[role] = user

        DriverProfile.objects.get_or_create(
            user=demo[User.Role.DRIVER],
            defaults={
                "licence_number": "DEMO-DRIVER-001",
                "licence_type": "LMV",
                "licence_expiry": timezone.localdate() + timedelta(days=365),
                "licence_document_id": "demo/driver-licence",
                "licence_document_format": "pdf",
                "experience_years": 5,
                "service_districts": "Ahmedabad",
            },
        )
        LabProfile.objects.get_or_create(
            user=demo[User.Role.LAB_OWNER],
            defaults={
                "lab_name": "Demo Soil & Water Lab",
                "registration_number": "DEMO-LAB-001",
                "address": "Ahmedabad, Gujarat",
                "service_areas": "Ahmedabad",
                "registration_document_id": "demo/lab-accreditation",
                "registration_document_format": "pdf",
            },
        )

        farmer = demo[User.Role.FARMER]
        listing, _ = Listing.objects.get_or_create(
            seller=farmer,
            title="Demo organic wheat",
            defaults={
                "description": "Locally harvested wheat, cleaned and ready for collection.",
                "category": Listing.Category.CROPS,
                "price": Decimal("28.50"),
                "quantity": Decimal("500"),
                "unit": "kg",
                "district": "Ahmedabad",
                "active": True,
            },
        )
        Listing.objects.get_or_create(
            seller=demo[User.Role.PHARMA],
            title="Demo crop care supplies",
            defaults={
                "description": "Sample listing for verified crop protection products.",
                "category": Listing.Category.CROP_CARE,
                "price": Decimal("450"),
                "quantity": Decimal("25"),
                "unit": "pack",
                "district": "Ahmedabad",
                "active": True,
            },
        )
        job, _ = Job.objects.get_or_create(
            farmer=farmer,
            title="Demo harvest helper",
            defaults={
                "description": "Help with harvesting and sorting this week's wheat crop.",
                "district": "Ahmedabad",
                "daily_wage": Decimal("650"),
                "work_date": timezone.localdate() + timedelta(days=2),
                "workers_needed": 2,
            },
        )
        JobApplication.objects.get_or_create(
            job=job,
            worker=demo[User.Role.WORKER],
            defaults={"message": "Available and experienced with harvesting."},
        )
        vehicle, _ = Vehicle.objects.get_or_create(
            owner=demo[User.Role.VEHICLE],
            registration_number="GJ01DEMO",
            defaults={
                "vehicle_type": "Farm pickup",
                "capacity_kg": Decimal("1200"),
                "rate_per_km": Decimal("18"),
                "district": "Ahmedabad",
            },
        )

        buyer = demo[User.Role.COMPANY]
        requirement, _ = BulkRequirement.objects.get_or_create(
            company=buyer,
            title="Demo bulk wheat requirement",
            defaults={
                "description": "A demo bulk requirement for local wheat harvest.",
                "category": Listing.Category.CROPS,
                "quantity": Decimal("1000"),
                "unit": "kg",
                "district": "Ahmedabad",
                "target_price": Decimal("30"),
                "closes_on": timezone.localdate() + timedelta(days=14),
            },
        )
        FarmerOffer.objects.get_or_create(
            requirement=requirement,
            farmer=farmer,
            defaults={
                "quantity": Decimal("250"),
                "unit_price": Decimal("29"),
                "message": "Fresh local wheat available for collection.",
            },
        )
        order = Order.objects.filter(listing=listing, buyer=buyer).first()
        if not order and listing.active and listing.status == Listing.Status.APPROVED:
            order = create_order(
                listing_id=listing.pk,
                buyer=buyer,
                quantity=Decimal("10"),
                payment_method=Order.PaymentMethod.COD,
            )
        if order:
            DeliveryTask.objects.get_or_create(order=order)
        pickup_at = timezone.make_aware(
            datetime.combine(timezone.localdate() + timedelta(days=1), time(hour=9))
        )
        VehicleBooking.objects.get_or_create(
            vehicle=vehicle,
            requester=buyer,
            pickup_at=pickup_at,
            defaults={
                "duration_hours": Decimal("2"),
                "pickup_district": "Ahmedabad",
                "destination": "Central grain market",
                "distance_km": Decimal("12"),
                "estimated_total": Decimal("216"),
            },
        )
        if order:
            SellerLedger.objects.get_or_create(
                order=order,
                defaults={"seller": farmer, "amount_owed": order.total},
            )
        self.stdout.write(self.style.SUCCESS("Development demo data is ready."))
        self.stdout.write(
            "Demo accounts: farmer, shopkeeper, pharma, company, worker, delivery, vehicle, driver, lab"
        )
        self.stdout.write(f"Password for newly created demo accounts: {password}")
