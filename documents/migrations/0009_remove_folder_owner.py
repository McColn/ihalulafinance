from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [('documents', '0008_retire_personal_folders')]

    operations = [migrations.RemoveField(model_name='folder', name='owner')]
