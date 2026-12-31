"""
Monthly salary breakdown: gross, deductions and take-home pay.

Statutory deductions use the rates in Company settings. PAYE follows the
Tanzania mainland monthly bands and is charged on gross minus the NSSF and
NHIF contributions.
"""
from decimal import ROUND_HALF_UP, Decimal
from django.utils.translation import gettext

# (upper limit of the band, rate %): None means "and above".
PAYE_BANDS = [
    (Decimal("270000"), Decimal("0")),
    (Decimal("520000"), Decimal("8")),
    (Decimal("760000"), Decimal("20")),
    (Decimal("1000000"), Decimal("25")),
    (None, Decimal("30")),
]

CENT = Decimal("0.01")


def money(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def paye(taxable):
    """Monthly PAYE on a taxable income."""
    taxable = Decimal(taxable)
    tax, lower = Decimal("0"), Decimal("0")
    for upper, rate in PAYE_BANDS:
        if taxable <= lower:
            break
        top = taxable if upper is None else min(taxable, upper)
        tax += (top - lower) * rate / 100
        if upper is None:
            break
        lower = upper
    return money(tax)


def _pct(rate):
    return f"{rate.normalize():f}%"


class Line:
    def __init__(self, key, name, basis, amount, tone):
        self.key, self.name, self.basis, self.amount, self.tone = key, name, basis, money(amount), tone
        self.share = 0  # % of gross, filled in by SalaryBreakdown


class SalaryBreakdown:
    OTHER_TONES = ["violet", "blue", "orange", "slate"]

    def __init__(self, gross, rates, statutory, others):
        """rates: object with nssf_rate, nhif_rate, heslb_rate.
        statutory: set of "nssf", "paye", "heslb", "nhif".
        others: OtherDeduction objects."""
        self.gross = money(gross)
        lines = []
        zero = Decimal("0")
        nssf = money(self.gross * rates.nssf_rate / 100) if "nssf" in statutory else zero
        nhif = money(self.gross * rates.nhif_rate / 100) if "nhif" in statutory else zero
        # PAYE is charged on gross less NSSF and NHIF.
        self.taxable = max(self.gross - nssf - nhif, zero)
        if "nssf" in statutory:
            lines.append(Line("nssf", "NSSF", f"{_pct(rates.nssf_rate)} of gross", nssf, "indigo"))
        if "paye" in statutory:
            lines.append(Line("paye", "PAYE", gettext("Income tax on gross less NSSF and NHIF"), paye(self.taxable), "rose"))
        if "heslb" in statutory:
            lines.append(Line("heslb", "HESLB", f"{_pct(rates.heslb_rate)} of gross",
                              self.gross * rates.heslb_rate / 100, "amber"))
        if "nhif" in statutory:
            lines.append(Line("nhif", "NHIF", f"{_pct(rates.nhif_rate)} of gross", nhif, "teal"))
        for i, other in enumerate(others):
            basis = f"{_pct(other.value)} of gross" if other.kind == "percent" else gettext("Fixed amount")
            lines.append(Line("other", other.name, basis, other.amount_for(self.gross),
                              self.OTHER_TONES[i % len(self.OTHER_TONES)]))
        self.lines = lines
        self.statutory = [line for line in lines if line.key != "other"]
        self.others = [line for line in lines if line.key == "other"]
        self.total = money(sum((line.amount for line in lines), Decimal("0")))
        self.net = self.gross - self.total
        self.is_negative = self.net < 0
        if self.gross:
            for line in lines:
                line.share = float(line.amount / self.gross * 100)
            self.net_share = max(0.0, float(self.net / self.gross * 100))
            self.total_share = float(self.total / self.gross * 100)
        else:
            self.net_share = self.total_share = 0.0

        # What the company pays on top of gross: not taken from the employee's pay.
        employer = []
        if "nssf" in statutory and rates.employer_nssf_rate:
            employer.append(Line("employer_nssf", "NSSF (employer)", f"{_pct(rates.employer_nssf_rate)} of gross",
                                 self.gross * rates.employer_nssf_rate / 100, "indigo"))
        if "nhif" in statutory and rates.employer_nhif_rate:
            employer.append(Line("employer_nhif", "NHIF (employer)", f"{_pct(rates.employer_nhif_rate)} of gross",
                                 self.gross * rates.employer_nhif_rate / 100, "teal"))
        if rates.sdl_rate:
            employer.append(Line("sdl", "SDL", f"{_pct(rates.sdl_rate)} of gross",
                                 self.gross * rates.sdl_rate / 100, "orange"))
        if rates.wcf_rate:
            employer.append(Line("wcf", "WCF", f"{_pct(rates.wcf_rate)} of gross",
                                 self.gross * rates.wcf_rate / 100, "violet"))
        self.employer_lines = employer
        self.employer_total = money(sum((line.amount for line in employer), Decimal("0")))
        self.cost = self.gross + self.employer_total  # total cost to the company

    def amount(self, key, lines=None):
        """The amount of one line by key ("nssf", "paye", "sdl", ...), 0 when it does not apply."""
        for line in (self.lines + self.employer_lines) if lines is None else lines:
            if line.key == key:
                return line.amount
        return Decimal("0.00")

    @classmethod
    def for_employee(cls, employee, company=None):
        if company is None:
            from core.models import CompanySettings
            company = CompanySettings.load()
        statutory = {key for key in ("nssf", "paye", "heslb", "nhif") if getattr(employee, f"deduct_{key}")}
        others = list(employee.other_deductions.all()) if employee.pk else []
        breakdown = cls(employee.gross_salary, company, statutory, others)
        breakdown.currency = company.currency
        return breakdown
