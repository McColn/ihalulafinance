from django.db import migrations, models
import django.db.models.deletion


def seed_and_move(apps, schema_editor):
    from employees.rank_defaults import LEGACY, seed
    LeadershipRank = apps.get_model("employees", "LeadershipRank")
    Employee = apps.get_model("employees", "Employee")
    seed(LeadershipRank)
    by_name = {r.name: r for r in LeadershipRank.objects.all()}
    for old, name in LEGACY.items():
        Employee.objects.filter(old_rank=old).update(rank=by_name[name])


def back(apps, schema_editor):
    from employees.rank_defaults import LEGACY
    Employee = apps.get_model("employees", "Employee")
    for old, name in LEGACY.items():
        Employee.objects.filter(rank__name=name).update(old_rank=old)


class Migration(migrations.Migration):

    dependencies = [
        ("employees", "0006_impersonate_permission"),
    ]

    operations = [
        migrations.CreateModel(
            name="LeadershipRank",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=80, unique=True)),
                ("level", models.PositiveSmallIntegerField(help_text="Higher is more senior. Requests go from a lower level to the next level up.", unique=True)),
                ("scope", models.CharField(choices=[("department", "Within their department"), ("company", "Company-wide")], default="department", help_text="Within their department: only holders in the sender's own department are offered. Company-wide: holders in any department (e.g. Directors).", max_length=12, verbose_name="Who can be tagged")),
                ("can_approve", models.BooleanField(default=False, help_text="Holders (and anyone acting for them) approve payment requests and tag who pays.", verbose_name="Gives the final approval")),
                ("for_department_heads", models.BooleanField(default=False, help_text="The head set on a department counts as this rank for that department, whatever their own rank. Only one rank can have this.", verbose_name="Department heads hold this rank")),
                ("color", models.CharField(choices=[("indigo", "Indigo"), ("blue", "Blue"), ("teal", "Teal"), ("green", "Green"), ("amber", "Amber"), ("orange", "Orange"), ("rose", "Rose"), ("violet", "Violet"), ("slate", "Slate")], default="slate", max_length=12)),
                ("description", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={"ordering": ["level"], "verbose_name": "leadership rank"},
        ),
        migrations.RenameField("employee", "rank", "old_rank"),
        migrations.AddField(
            model_name="employee",
            name="rank",
            field=models.ForeignKey(blank=True, help_text="Decides who can be tagged on a payment request: each rank sends to the next one up. Ranks are set in Settings -> Leadership ranks.", null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="employees", to="employees.leadershiprank", verbose_name="Leadership rank"),
        ),
        migrations.RunPython(seed_and_move, back),
        migrations.RemoveField("employee", "old_rank"),
    ]
