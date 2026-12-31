"""Personal folders, and access requests and grants on a file or a whole folder."""
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('documents', '0003_payment_receipts'),
    ]

    operations = [
        migrations.AddField(
            model_name='folder',
            name='owner',
            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                       related_name='personal_folder', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AlterField(
            model_name='accessrequest',
            name='document',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE,
                                    related_name='access_requests', to='documents.document'),
        ),
        migrations.AddField(
            model_name='accessrequest',
            name='folder',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE,
                                    related_name='access_requests', to='documents.folder'),
        ),
        migrations.AddField(
            model_name='accessrequest',
            name='decision_note',
            field=models.TextField(blank=True),
        ),
        migrations.RemoveConstraint(model_name='documentgrant', name='one_grant_per_person'),
        migrations.AlterField(
            model_name='documentgrant',
            name='document',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE,
                                    related_name='grants', to='documents.document'),
        ),
        migrations.AddField(
            model_name='documentgrant',
            name='folder',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE,
                                    related_name='grants', to='documents.folder'),
        ),
        migrations.AddConstraint(
            model_name='documentgrant',
            constraint=models.UniqueConstraint(condition=models.Q(('document__isnull', False)),
                                               fields=('document', 'user'), name='one_file_grant_per_person'),
        ),
        migrations.AddConstraint(
            model_name='documentgrant',
            constraint=models.UniqueConstraint(condition=models.Q(('document__isnull', True)),
                                               fields=('folder', 'user'), name='one_folder_grant_per_person'),
        ),
        migrations.AlterModelOptions(
            name='document',
            options={'ordering': ['title'], 'permissions': [
                ('manage_library', 'Manage folders: create folders, upload to any folder and move files'),
                ('open_all_documents', 'See, open and download every file'),
                ('approve_access', 'Decide requests to open or download files')]},
        ),
    ]
