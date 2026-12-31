from django.contrib.auth.models import Group


class Role(Group):
    """A named set of permissions given to employees (a Django auth group)."""

    class Meta:
        proxy = True
        ordering = ["name"]

    def __str__(self):
        return self.name
