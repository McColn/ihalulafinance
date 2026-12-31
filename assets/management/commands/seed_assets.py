"""
python manage.py seed_assets [--reset]

Sample asset register: categories, ~30 assets (laptops, phones, furniture, vehicles,
office equipment) assigned to existing employees or kept in the store, with
maintenance records, services due, warranties ending and a disposed asset, so every
page and filter has something. It goes through the same steps as the pages
(assign, return, maintenance, dispose), so each asset has a real history.
Nothing is written to the cash flow. Do not run it on a production database.
"""
import itertools
import random
from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

MARK = "[demo assets]"
D = Decimal

CATEGORIES = [
    ("IT equipment", "IT", "indigo", 3, "Laptops, desktops, monitors, printers"),
    ("Phones & tablets", "PHN", "teal", 2, "Company phones and tablets"),
    ("Furniture", "FUR", "amber", 8, "Desks, chairs, cabinets"),
    ("Vehicles", "VEH", "rose", 5, "Cars, vans and motorcycles"),
    ("Office equipment", "OFF", "violet", 5, "Copiers, projectors, safes, generators"),
]

# name, category code, brand, model, cost, months ago bought, depreciation, assign?, extras
ITEMS = [
    ("Laptop", "IT", "Dell", "Latitude 5440", "2850000", 14, "straight", True, {}),
    ("Laptop", "IT", "HP", "EliteBook 840 G9", "3100000", 26, "straight", True, {}),
    ("Laptop", "IT", "Lenovo", "ThinkPad E14", "2400000", 6, "straight", True, {}),
    ("Laptop", "IT", "Apple", "MacBook Air M2", "4200000", 9, "straight", True, {}),
    ("Laptop", "IT", "Dell", "Vostro 3520", "1950000", 40, "straight", False, {"condition": "fair"}),
    ("Desktop computer", "IT", "HP", "ProDesk 400 G7", "1750000", 30, "straight", True, {}),
    ("Monitor 24\"", "IT", "Samsung", "S24R350", "420000", 18, "straight", True, {}),
    ("Laser printer", "IT", "HP", "LaserJet Pro M404dn", "980000", 22, "straight", False,
     {"location": "Head office, Finance", "service": 12}),
    ("Network switch", "IT", "Cisco", "CBS250-24T", "1350000", 34, "straight", False,
     {"location": "Server room"}),
    ("Smartphone", "PHN", "Samsung", "Galaxy A54", "980000", 8, "straight", True, {}),
    ("Smartphone", "PHN", "Apple", "iPhone 13", "2100000", 15, "straight", True, {}),
    ("Smartphone", "PHN", "Tecno", "Camon 20", "520000", 4, "straight", True, {}),
    ("Tablet", "PHN", "Samsung", "Galaxy Tab A8", "650000", 20, "straight", False, {"status": "repair",
                                                                                   "condition": "broken"}),
    ("Executive desk", "FUR", "Victoria", "Exec 180", "1450000", 48, "straight", False,
     {"location": "Head office, MD's office"}),
    ("Office chair", "FUR", "Ergo", "Mesh Pro", "380000", 12, "straight", True, {}),
    ("Office chair", "FUR", "Ergo", "Mesh Pro", "380000", 12, "straight", True, {}),
    ("Filing cabinet", "FUR", "Steelcase", "4-drawer", "520000", 60, "straight", False,
     {"location": "Registry"}),
    ("Conference table", "FUR", "Victoria", "Board 10-seater", "2600000", 36, "straight", False,
     {"location": "Board room"}),
    ("Toyota Hilux double cabin", "VEH", "Toyota", "Hilux 2.4 GD-6", "98000000", 30, "reducing", True,
     {"serial": "T 412 DKZ", "service": -5, "insurance": 20}),
    ("Toyota Probox", "VEH", "Toyota", "Probox", "28000000", 44, "reducing", True,
     {"serial": "T 207 DFA", "service": 9}),
    ("Motorcycle", "VEH", "Honda", "XR150L", "6200000", 18, "reducing", True,
     {"serial": "MC 551 CKZ", "service": 25}),
    ("Photocopier", "OFF", "Canon", "imageRUNNER 2425", "7800000", 28, "straight", False,
     {"location": "Head office, ground floor", "service": 3, "warranty": 15}),
    ("Projector", "OFF", "Epson", "EB-X51", "1650000", 16, "straight", False, {"location": "Board room"}),
    ("Generator 20 kVA", "OFF", "Perkins", "FG Wilson P22", "24000000", 50, "straight", False,
     {"location": "Back yard", "service": -12, "insurance": -10}),
    ("Fireproof safe", "OFF", "Chubb", "Duo 120", "3900000", 70, "none", False, {"location": "Finance"}),
    ("Air conditioner", "OFF", "LG", "Dual Inverter 18k", "1850000", 24, "straight", False,
     {"location": "Server room", "service": 18}),
    ("Water dispenser", "OFF", "Hisense", "WD-3", "350000", 10, "none", False, {"location": "Kitchen"}),
    ("Laptop", "IT", "HP", "ProBook 450 G8", "2300000", 2, "straight", False, {"warranty": 340}),
    ("Spare laptop", "IT", "Lenovo", "IdeaPad 3", "1400000", 38, "straight", False, {"lost": True}),
]


class Command(BaseCommand):
    help = "Add a sample asset register (categories, assets, holders, maintenance) for trying the Assets pages."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Remove assets from an earlier run first.")

    def handle(self, *args, reset=False, **options):
        from assets.models import Asset
        earlier = Asset.objects.filter(notes__endswith=MARK)
        if earlier.exists() and not reset:
            raise CommandError("Sample assets are already there. Run with --reset to make them again.")
        with transaction.atomic():
            if reset:
                earlier.delete()
            n = self.build()
        self.stdout.write(self.style.SUCCESS(f"Sample asset register added: {n} assets."))
        self.stdout.write("Open Assets in the sidebar (e.g. as accountant@example.com, password Demo@12345).")

    def build(self):
        from employees.models import Employee

        from assets import services as flow
        from assets.models import Asset, AssetCategory, AssetEvent, Maintenance

        rng = random.Random(42)
        today = timezone.localdate()
        cats = {}
        for name, code, color, life, desc in CATEGORIES:
            cat, _ = AssetCategory.objects.get_or_create(code=code, defaults={
                "name": name, "color": color, "useful_life_years": life, "description": desc})
            cats[code] = cat
        people = list(Employee.objects.filter(is_active=True).select_related("department").order_by("pk"))
        if not people:
            raise CommandError("Add employees first (python manage.py seed_demo).")
        actor = (Employee.objects.filter(email="accountant@example.com").first()
                 or Employee.objects.filter(is_superuser=True).first() or people[0])
        suppliers = ["Tech Hub Ltd", "Computer Corner", "Victoria Furniture", "CFAO Motors", "Office Plus",
                     "Simba Electronics"]
        holders = itertools.cycle(rng.sample(people, len(people)))

        count = 0
        for name, code, brand, model, cost, months, method, assign, extra in ITEMS:
            cat = cats[code]
            bought = today - timedelta(days=int(months * 30.4))
            asset = Asset(
                name=name, category=cat, brand=brand, model_name=model,
                serial_number=extra.get("serial") or f"{brand[:2].upper()}{rng.randint(10_000_000, 99_999_999)}",
                condition=extra.get("condition", "new" if months < 6 else "good"),
                location=extra.get("location", "Head office"), purchase_date=bought,
                supplier=rng.choice(suppliers), invoice_number=f"INV-{rng.randint(1000, 9999)}",
                purchase_cost=D(cost), depreciation=method,
                useful_life_years=cat.useful_life_years if method == "straight" else None,
                depreciation_rate=D("25") if method == "reducing" else None,
                salvage_value=(D(cost) * D("0.1")).quantize(D("1")) if method != "none" else None,
                warranty_expires=(today + timedelta(days=extra["warranty"])) if "warranty" in extra
                else bought + timedelta(days=365 * (3 if code == "VEH" else 1)),
                next_service=(today + timedelta(days=extra["service"])) if "service" in extra else None,
                notes=MARK)
            if code == "VEH":
                asset.insurer, asset.insurance_policy = "Jubilee Insurance", f"MV/{rng.randint(10000, 99999)}"
                asset.insurance_expires = today + timedelta(days=extra.get("insurance", 200))
            if "insurance" in extra and code != "VEH":
                asset.insurer, asset.insurance_expires = "Britam", today + timedelta(days=extra["insurance"])
            flow.create(asset, actor)
            AssetEvent.objects.filter(asset=asset).update(created_at=timezone.make_aware(
                timezone.datetime.combine(bought, timezone.datetime.min.time()).replace(hour=10)))
            if assign:
                person = next(holders)
                flow.assign(asset, actor, person, on=bought + timedelta(days=3), note="Issued with accessories.")
            if extra.get("status") == "repair":
                flow.set_status(asset, actor, Asset.Status.REPAIR, "Cracked screen, sent to the technician.")
            if extra.get("lost"):
                flow.set_status(asset, actor, Asset.Status.LOST, "Reported stolen from the car park (police RB/1123).")
            # Some history of services.
            if code in ("VEH", "OFF") and months > 6:
                for k in range(1, min(4, months // 6) + 1):
                    day = today - timedelta(days=int(months * 30.4) - 150 * k)
                    if day >= today:
                        break
                    Maintenance.objects.create(
                        asset=asset, date=day, kind="service" if k % 3 else "repair",
                        description={"VEH": "Engine oil, filters and brake check", "OFF": "Cleaning and parts check"}[code]
                        if k % 3 else "Replaced worn parts",
                        vendor="Toyota Tanzania" if code == "VEH" else "Office Plus Service",
                        cost=D(rng.choice([85000, 120000, 240000, 450000])), created_by=actor)
            count += 1

        # One handed back, one moved to another person, one disposed.
        laptops = list(Asset.objects.filter(notes=MARK, category=cats["IT"], assigned_to__isnull=False)[:2])
        if laptops:
            flow.return_asset(laptops[0], actor, "fair", "IT store", "Returned after the contract ended.")
        if len(laptops) > 1 and len(people) > 2:
            flow.assign(laptops[1], actor, next(holders), note="Transferred to the new officer.")
        old = Asset.objects.filter(notes=MARK, category=cats["IT"], name="Laptop", condition="fair").first()
        if old:
            flow.dispose(old, actor, today - timedelta(days=20), "sold", D("450000"), "Staff auction")
        return count
