from django.utils.translation import gettext_lazy as _


INDEXABLE_URL_NAMES = (
    "home",
    "about",
    "contact",
    "privacy",
    "terms",
    "refunds",
    "marketplace",
    "tractor_board",
    "equipment_board",
    "job_board",
    "vehicle_board",
    "driver_board",
    "lab_board",
    "bulk_board",
)

SEO_DESCRIPTIONS = {
    "home": _("Connect with farmers, buyers, farm workers and trusted agricultural service providers across India."),
    "about": _("Learn how InnovateFarmEasy360 connects India's farming communities and local agricultural businesses."),
    "contact": _("Contact the InnovateFarmEasy360 team for help with accounts, listings, orders and partnerships."),
    "privacy": _("Read how InnovateFarmEasy360 handles account, listing and transaction information."),
    "terms": _("Review the terms for using InnovateFarmEasy360 marketplace and agricultural services."),
    "refunds": _("Understand payment, cancellation and refund policies for InnovateFarmEasy360 orders."),
    "marketplace": _("Browse crops, agricultural supplies and local services from approved sellers across India."),
    "tractor_board": _("Compare new and used tractors offered by approved dealerships for farms across India."),
    "equipment_board": _("Find agricultural equipment and tools offered by approved local dealers."),
    "job_board": _("Explore seasonal and daily farm work opportunities shared by farmers in your area."),
    "vehicle_board": _("Find approved vehicles available for agricultural transport and local farm bookings."),
    "driver_board": _("Connect with drivers whose licences are verified for agricultural transport work."),
    "lab_board": _("Browse approved agricultural laboratory tests for soil, water, seeds and crops."),
    "bulk_board": _("Explore bulk produce requirements shared by companies, mills and agricultural buyers."),
}
