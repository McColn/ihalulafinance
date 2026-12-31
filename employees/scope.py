"""
Whose employee records a person may open and change.

The permissions (view, edit, export...) say what someone may do; this says to whom. A head of
department is kept to the people of their own department(s). Directors and HR, who may see every
payment request or every leave, are not, even when they head a department. Everyone else with
the permission sees all employees, as before.
"""
from .models import Department, Employee

COMPANY_WIDE = ("payments.view_all_requests", "leaves.view_all_leaves")


def sees_company(user):
    """Directors and HR. The company report does not count: accountants have it, and some of them
    may see employees too."""
    return user.has_perm("employees.view_employee") and any(user.has_perm(p) for p in COMPANY_WIDE)


def headed_departments(user, on=None):
    """The departments this person heads, and those whose head they stand in for (Ag.) today."""
    from .ranks import desk_ids
    return list(Department.objects.filter(head_id__in=desk_ids(user, on)).order_by("name"))


def limited_to(user):
    """The departments this person is kept to, or None when nothing limits them. Standing in for a
    head adds a department to a head's own; it does not limit someone who heads none."""
    if not hasattr(user, "_limited_to"):  # request.user is new on every request
        limited = not sees_company(user) and Department.objects.filter(head=user).exists()
        user._limited_to = headed_departments(user) if limited else None
    return user._limited_to


def visible(user, queryset=None):
    """The employees on this person's list."""
    queryset = Employee.objects.all() if queryset is None else queryset
    departments = limited_to(user)
    return queryset if departments is None else queryset.filter(department__in=departments)


def can_reach(user, employee):
    """May their permissions be used on this person? Their own record always counts."""
    departments = limited_to(user)
    return departments is None or employee.pk == user.pk or employee.department_id in {d.pk for d in departments}


def can_open(user, employee):
    """May they open this profile? (Links to it are only shown when they may.)"""
    return employee.pk == user.pk or (user.has_perm("employees.view_employee") and can_reach(user, employee))
