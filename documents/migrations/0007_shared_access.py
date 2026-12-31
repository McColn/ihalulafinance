"""Access for whole departments, and a folder for payment receipts."""
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('employees', '0009_employee_language'),
        ('documents', '0006_drop_approval_flow'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='document',
            options={'ordering': ['title'], 'permissions': [
                ('manage_library', 'Create and manage folders, and move files between them'),
                ('open_all_documents', 'See, open and download every file'),
                ('approve_access', 'Decide access requests and share files and folders')]},
        ),
        migrations.AddField(
            model_name='folder',
            name='for_receipts',
            field=models.BooleanField(default=False, editable=False),
        ),
        migrations.AddField(
            model_name='documentgrant',
            name='department',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE,
                                    related_name='document_grants', to='employees.department'),
        ),
        migrations.AlterField(
            model_name='documentgrant',
            name='user',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE,
                                    related_name='document_grants', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddConstraint(
            model_name='documentgrant',
            constraint=models.UniqueConstraint(condition=models.Q(('document__isnull', False)),
                                               fields=('document', 'department'), name='one_file_grant_per_department'),
        ),
        migrations.AddConstraint(
            model_name='documentgrant',
            constraint=models.UniqueConstraint(condition=models.Q(('document__isnull', True)),
                                               fields=('folder', 'department'), name='one_folder_grant_per_department'),
        ),
    ]
