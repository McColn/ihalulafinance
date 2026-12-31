from decimal import Decimal

from django.db import migrations, models


def default_rate(apps, schema_editor):
    """The old PSSF default (5%) becomes the NSSF employee share (10%)."""
    apps.get_model("core", "CompanySettings").objects.filter(nssf_rate=Decimal("5")).update(nssf_rate=Decimal("10"))


class Migration(migrations.Migration):
    dependencies = [("core", "0002_payroll_rates")]

    operations = [
        migrations.RenameField("companysettings", "pssf_rate", "nssf_rate"),
        migrations.AlterField(
            model_name="companysettings", name="nssf_rate",
            field=models.DecimalField("NSSF rate (%)", max_digits=5, decimal_places=2, default=Decimal("10"),
                                      help_text="Employee's share of the pension contribution, as a % of gross."),
        ),
        migrations.RunPython(default_rate, migrations.RunPython.noop),
    ]
