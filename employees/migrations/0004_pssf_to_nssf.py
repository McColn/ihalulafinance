from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("employees", "0003_salary_and_deductions")]

    operations = [
        migrations.RenameField("employee", "deduct_pssf", "deduct_nssf"),
        migrations.AlterField(
            model_name="employee", name="deduct_nssf",
            field=models.BooleanField("NSSF", default=True, help_text="Social security fund (employee share)."),
        ),
    ]
