"""
Leadership ranks and acting leaders (Ag. / Kaimu): who a request may be sent to.

The ladder lives in Settings -> Leadership ranks (LeadershipRank), lowest level
first. Employees without a rank hold the lowest one.

* A request goes to the **next rank up** that has someone to receive it:
  - a "within their department" rank offers only holders in the sender's own
    department;
  - a "company-wide" rank (e.g. Director) offers holders anywhere.
  Nobody can skip a rank that has holders; an empty rank is passed over so a
  request never gets stuck.
* At the top, a rank that gives the final approval may pass it to a peer.
* The head set on a department holds the rank marked "Department heads hold
  this rank" for that department, whatever their own rank says.
* Ranks marked "Gives the final approval" approve and tag who pays.

An acting assignment makes its leader "away" for its dates: the leader cannot be
tagged; the acting person is offered in their place, holds the leader's ranks,
and may act on whatever waits on the leader's desk.
"""
from django.db.models import Q
from django.utils import timezone

from .models import ActingAssignment, Department, Employee, LeadershipRank


def _today(on=None):
    return on or timezone.localdate()


# ---------------------------------------------------------------- the ladder
def ladder():
    """All ranks, lowest first."""
    return list(LeadershipRank.objects.order_by("level"))


def lowest(ranks=None):
    ranks = ladder() if ranks is None else ranks
    return ranks[0] if ranks else None


def head_rank(ranks=None):
    ranks = ladder() if ranks is None else ranks
    return next((r for r in ranks if r.for_department_heads), None)


def rank_of(person, ranks=None):
    """A person's own rank (the lowest when none is set)."""
    if person.rank_id:
        return person.rank
    return lowest(ranks)


def _level(rank):
    return rank.level if rank else -1


# ---------------------------------------------------------------- acting
def current_actings(on=None):
    on = _today(on)
    return (ActingAssignment.objects.filter(start_date__lte=on, end_date__gte=on, leader__is_active=True,
                                            acting__is_active=True)
            .select_related("leader", "leader__department", "leader__rank", "acting", "acting__department"))


def away_ids(on=None):
    """Leaders who have an acting person today."""
    return set(current_actings(on).values_list("leader_id", flat=True))


def acting_leaders(user, on=None):
    """The leaders this person stands in for today."""
    return [a.leader for a in current_actings(on).filter(acting=user)]


def desk_ids(user, on=None):
    """Whose desk this person may act on: their own and those of the leaders they act for."""
    return [user.pk] + [leader.pk for leader in acting_leaders(user, on)]


# ---------------------------------------------------------------- capacities
def own_capacities(person, ranks=None):
    """(rank, department id) pairs a person holds in their own right."""
    ranks = ladder() if ranks is None else ranks
    caps = [(rank_of(person, ranks), person.department_id)]
    head = head_rank(ranks)
    if head:
        for dept_id in Department.objects.filter(head=person).values_list("pk", flat=True):
            caps.append((head, dept_id))
    return [(r, d) for r, d in caps if r is not None]


def capacities(person, on=None, ranks=None):
    """Every (rank, department id, acting_for) a person may act in today."""
    ranks = ladder() if ranks is None else ranks
    caps = [(rank, dept, None) for rank, dept in own_capacities(person, ranks)]
    for leader in acting_leaders(person, on):
        caps += [(rank, dept, leader) for rank, dept in own_capacities(leader, ranks)]
    return caps


def top_rank(person, on=None):
    return max((c[0] for c in capacities(person, on)), key=_level, default=None)


def is_leader(person, on=None):
    """Anyone above the lowest rank (in their own right) may appoint an acting person."""
    ranks = ladder()
    base = _level(lowest(ranks))
    return any(_level(rank) > base for rank, _ in own_capacities(person, ranks))


def leaders_queryset():
    """Employees above the lowest rank, or heading a department."""
    base = lowest()
    above = Q(rank__level__gt=base.level) if base else Q(rank__isnull=False)
    return Employee.objects.filter(above | Q(departments_led__isnull=False)).distinct()


def can_approve(person, on=None):
    """Holds (or acts for someone holding) a rank that gives the final approval."""
    return any(rank.can_approve for rank, _, _ in capacities(person, on))


is_director = can_approve  # older name


# ---------------------------------------------------------------- routing
def holders(rank, dept_id=None, on=None, ranks=None):
    """Who can be tagged at a rank (in a department, unless company-wide): [(person, acting_for)].

    Away leaders are left out; their acting person is offered instead."""
    ranks = ladder() if ranks is None else ranks
    company = rank.scope == LeadershipRank.Scope.COMPANY
    if not company and not dept_id:
        return []
    where = Q(rank=rank)
    if rank == lowest(ranks):
        where |= Q(rank__isnull=True)
    if not company:
        where &= Q(department_id=dept_id)
    if rank.for_department_heads:
        where |= Q(departments_led__isnull=False) if company else Q(departments_led__pk=dept_id)
    people = list(Employee.objects.filter(where, is_active=True).distinct().select_related("department", "rank"))
    away = away_ids(on)
    out = [(p, None) for p in people if p.pk not in away]
    ids = {p.pk for p in people}
    out += [(a.acting, a.leader) for a in current_actings(on) if a.leader_id in ids]
    return out


def next_desks(person, on=None):
    """Who this person may send a request to, one rank up: [(person, acting_for)], no duplicates."""
    ranks = ladder()
    found, seen = [], {person.pk}

    def add(items):
        for p, acting_for in items:
            if p.pk not in seen:
                seen.add(p.pk)
                found.append((p, acting_for))

    for rank, dept_id, _ in capacities(person, on, ranks):
        options = []
        for up in (r for r in ranks if r.level > rank.level):
            options = [o for o in holders(up, dept_id, on, ranks) if o[0].pk != person.pk]
            if options:
                break  # the first rank up that has someone: no skipping
        if not options and rank.can_approve:
            options = holders(rank, dept_id, on, ranks)  # at the top: a fellow approver
        add(options)
    return found


def label(person, acting_for=None):
    """How a person is shown when tagging: "Head of Finance", or "Ag. Head of Finance · for Rehema"."""
    if acting_for:
        role = acting_for.job_title or acting_for.rank_name
        return f"Ag. {role} · for {acting_for.full_name}"
    return person.job_title or person.rank_name
