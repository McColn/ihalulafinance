"""The standard leadership ladder, seeded on first install (and by `manage.py seed_ranks`).

(name, level, scope, can_approve, for_department_heads, color, description), lowest first.
"""
DEFAULT_RANKS = [
    ("Staff", 10, "department", False, False, "slate",
     "Everyone starts here. Sends requests to the next leader up in their own department."),
    ("Supervisor", 20, "department", False, False, "blue",
     "Leads a team inside a department. Recommends requests up to the head of department."),
    ("Head of department / Manager", 30, "department", False, True, "violet",
     "Leads a department (the head set on a department holds this rank for it). Recommends requests to a Director."),
    ("Director", 40, "company", True, False, "amber",
     "Company-wide leadership. Gives the final approval and tags the accountant who pays."),
]
# Old fixed ranks (before ranks became editable) -> default rank name.
LEGACY = {"staff": "Staff", "supervisor": "Supervisor", "head": "Head of department / Manager", "director": "Director"}


def seed(LeadershipRank):
    """Add any missing standard rank (by name); existing ranks are left as they are. Returns how many were added."""
    added = 0
    used_levels = set(LeadershipRank.objects.values_list("level", flat=True))
    heads_taken = LeadershipRank.objects.filter(for_department_heads=True).exists()
    for name, level, scope, approve, heads, color, desc in DEFAULT_RANKS:
        if LeadershipRank.objects.filter(name__iexact=name).exists():
            continue
        while level in used_levels:
            level += 1
        LeadershipRank.objects.create(name=name, level=level, scope=scope, can_approve=approve,
                                      for_department_heads=heads and not heads_taken, color=color, description=desc)
        used_levels.add(level)
        heads_taken = heads_taken or heads
        added += 1
    return added
