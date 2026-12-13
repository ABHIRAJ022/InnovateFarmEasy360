from django.db import migrations


ALL_AREA_ADMIN_PERMISSIONS = [
    "users",
    "documents",
    "listings",
    "professionals",
    "complaints",
    "orders",
    "videos",
]


def clear_implicit_permissions(apps, schema_editor):
    AreaAdminAssignment = apps.get_model("market", "AreaAdminAssignment")
    AdminInvitation = apps.get_model("market", "AdminInvitation")
    database = schema_editor.connection.alias
    AreaAdminAssignment.objects.using(database).filter(
        permissions=ALL_AREA_ADMIN_PERMISSIONS
    ).update(permissions=[])
    AdminInvitation.objects.using(database).filter(
        permissions=ALL_AREA_ADMIN_PERMISSIONS
    ).update(permissions=[])


class Migration(migrations.Migration):
    dependencies = [
        ("market", "0008_admininvitation_permissions_and_more"),
    ]

    operations = [
        migrations.RunPython(clear_implicit_permissions, migrations.RunPython.noop),
    ]
