import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal as D
from io import BytesIO, StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from accounts.models import Role
from accounts.permissions import catalog_permissions
from core.models import Notification
from core.navigation import build_menu
from employees.models import Department, Employee
from finance.models import Expense, Income

from . import services as flow
from .models import Asset, AssetCategory, AssetEvent, Maintenance

MEDIA = tempfile.mkdtemp(prefix="cms-test-assets-")


def make_role(name, *keys):
    perms = catalog_permissions()
    role = Role.objects.create(name=name)
    role.permissions.set([perms[k] for k in keys])
    return role


@override_settings(MEDIA_ROOT=MEDIA)
class AssetTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.ops = Department.objects.create(name="Operations")
        self.officer = Employee.objects.create_user("o@corp.test", "x", first_name="Olga", last_name="Officer")
        self.officer.groups.add(make_role("Asset officer", "assets.view_asset", "assets.add_asset",
                                          "assets.change_asset", "assets.delete_asset",
                                          "assets.manage_asset_categories"))
        self.sara = Employee.objects.create_user("s@corp.test", "x", first_name="Sara", last_name="Staff",
                                                 department=self.ops)
        self.juma = Employee.objects.create_user("j@corp.test", "x", first_name="Juma", last_name="Ali")
        self.it = AssetCategory.objects.create(name="IT equipment", code="IT", useful_life_years=3)
        self.client.force_login(self.officer)

    def add(self, **data):
        base = {"name": "Laptop", "category": self.it.pk, "condition": "new", "status": "in_store",
                "depreciation": "none"}
        base.update(data)
        return self.client.post(reverse("asset_add"), base)

    # ------------------------------------------------------------------ adding
    def test_add_numbers_the_tag_and_writes_history(self):
        r = self.add(brand="Dell", model_name="Latitude", serial_number="SN1")
        asset = Asset.objects.get()
        self.assertRedirects(r, asset.get_absolute_url())
        self.assertEqual(asset.tag, "IT-0001")
        self.add()
        self.assertEqual(Asset.objects.latest("pk").tag, "IT-0002")
        self.add(tag="it-0010")  # own tags are kept (upper case)
        self.assertTrue(Asset.objects.filter(tag="IT-0010").exists())
        self.assertContains(self.add(tag="IT-0010"), "Another asset already has this tag.")
        self.add()
        self.assertEqual(Asset.objects.latest("pk").tag, "IT-0011")
        self.assertEqual(asset.events.get().kind, "created")
        self.assertFalse(Expense.objects.exists())  # value is optional, nothing goes to the cash flow

    def test_add_assigned_and_record_purchase(self):
        self.add(assigned_to=self.sara.pk, purchase_cost="2,400,000", purchase_date="2026-01-10",
                 supplier="Tech Hub", record_purchase="on")
        asset = Asset.objects.get()
        self.assertEqual((asset.status, asset.assigned_to, asset.department), ("in_use", self.sara, None))
        self.assertEqual([e.kind for e in asset.events.order_by("pk")], ["created", "assigned"])
        self.assertTrue(Notification.objects.filter(recipient=self.sara, text__contains="assigned you IT-0001").exists())
        expense = Expense.objects.get()
        self.assertEqual((expense.amount, expense.category, expense.payee), (D("2400000"), "equipment", "Tech Hub"))
        self.assertEqual(asset.purchase_expense, expense)

    def test_validation(self):
        r = self.add(depreciation="straight")
        for text in ("Enter the purchase cost to depreciate it.", "Enter the purchase date to depreciate it.",
                     "How many years will it be used?"):
            self.assertContains(r, text)
        r = self.add(purchase_cost="100", salvage_value="200")
        self.assertContains(r, "cannot be more than the purchase cost")
        r = self.add(purchase_date=(timezone.localdate() + timedelta(days=2)).isoformat())
        self.assertContains(r, "cannot be in the future")
        self.assertFalse(Asset.objects.exists())

    # ------------------------------------------------------------------ value
    def test_depreciation(self):
        today = timezone.localdate()
        a = Asset(tag="X", name="Van", category=self.it, purchase_cost=D("1000000"), salvage_value=D("100000"),
                  purchase_date=today - timedelta(days=round(365.25 * 1.5)), depreciation="straight",
                  useful_life_years=3)
        self.assertAlmostEqual(float(a.book_value), 550000, delta=500)  # 900,000 over 3 years: 300,000 a year
        self.assertAlmostEqual(float(a.accumulated_depreciation), 450000, delta=500)
        self.assertEqual(len(a.schedule()), 3)
        self.assertEqual(a.schedule()[-1]["closing"], D("100000.00"))
        a.purchase_date = today - timedelta(days=365 * 10)
        self.assertEqual(a.book_value, D("100000.00"))  # never below the residual value
        a.depreciation, a.depreciation_rate = "reducing", D("25")
        a.purchase_date = today - timedelta(days=round(365.25 * 2))
        self.assertAlmostEqual(float(a.book_value), 562500, delta=500)  # 1,000,000 × 0.75²
        a.current_value = D("700000")
        self.assertEqual((a.book_value, a.value_source), (D("700000"), "valuation"))
        a.status = "disposed"
        self.assertEqual(a.book_value, 0)
        self.assertIsNone(Asset(tag="Y", name="Chair", category=self.it).book_value)  # no value: optional

    # ------------------------------------------------------------------ actions
    def act(self, asset, action, **data):
        return self.client.post(reverse("asset_act", args=[asset.pk, action]), data)

    def test_assign_hand_over_and_return(self):
        self.add()
        asset = Asset.objects.get()
        self.act(asset, "assign", person=self.sara.pk, on=timezone.localdate().isoformat(), location="Room 4")
        asset.refresh_from_db()
        self.assertEqual((asset.assigned_to, asset.status, asset.department, asset.location),
                         (self.sara, "in_use", self.ops, "Room 4"))
        self.act(asset, "assign", person=self.juma.pk, on=timezone.localdate().isoformat())
        asset.refresh_from_db()
        self.assertEqual(asset.assigned_to, self.juma)
        self.assertTrue(Notification.objects.filter(recipient=self.sara, text__contains="handed over").exists())
        self.act(asset, "return", condition="fair", location="IT store", note="Battery weak")
        asset.refresh_from_db()
        self.assertEqual((asset.assigned_to, asset.status, asset.condition, asset.location),
                         (None, "in_store", "fair", "IT store"))
        kinds = [e.kind for e in asset.events.order_by("pk")]
        self.assertEqual(kinds, ["created", "assigned", "returned", "assigned", "returned"])
        r = self.act(asset, "assign", on=timezone.localdate().isoformat())  # nobody chosen
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "data-open-on-load")

    def test_maintenance_status_and_due(self):
        self.add()
        asset = Asset.objects.get()
        today = timezone.localdate()
        Asset.objects.filter(pk=asset.pk).update(next_service=today - timedelta(days=3))
        self.assertEqual(list(flow.maintenance_due()), [asset])
        self.assertContains(self.client.get(reverse("maintenance_list")), asset.tag)
        request = self.client.get(reverse("asset_list")).wsgi_request
        menu = {c["label"]: c["badge"] for g in build_menu(request) if g["key"] == "assets" for c in g["children"]}
        self.assertEqual(menu["Maintenance"], 1)

        self.act(asset, "maintenance", date=today.isoformat(), kind="service", description="Cleaned fans",
                 vendor="Tech Hub", cost="85,000", next_due=(today + timedelta(days=180)).isoformat(),
                 record_expense="on", status_after="in_use")
        asset.refresh_from_db()
        record = Maintenance.objects.get()
        self.assertEqual((asset.next_service, asset.status), (today + timedelta(days=180), "in_use"))
        self.assertEqual((record.expense.amount, record.expense.category), (D("85000"), "maintenance"))
        self.assertEqual(list(flow.maintenance_due()), [])
        r = self.act(asset, "maintenance", date=today.isoformat(), kind="repair", description="X",
                     next_due=today.isoformat())
        self.assertContains(r, "must come after this one")

        self.act(asset, "status", status="lost", note="Stolen")
        asset.refresh_from_db()
        self.assertEqual(asset.status, "lost")
        self.act(asset, "status", status="disposed")  # not through here
        asset.refresh_from_db()
        self.assertEqual(asset.status, "lost")

    def test_dispose_and_restore(self):
        self.add(assigned_to=self.sara.pk)
        asset = Asset.objects.get()
        self.act(asset, "dispose", on=timezone.localdate().isoformat(), method="sold", amount="300,000",
                 record_income="on", note="Staff auction")
        asset.refresh_from_db()
        self.assertEqual((asset.status, asset.assigned_to, asset.book_value), ("disposed", None, 0))
        income = Income.objects.get()
        self.assertEqual((income.amount, income.category, income.received_from), (D("300000"), "asset_sale",
                                                                                   "Staff auction"))
        listed = lambda **q: list(self.client.get(reverse("asset_list"), q).context["page"].object_list)
        self.assertEqual(listed(), [])  # hidden by default
        self.assertEqual(listed(disposed="1"), [asset])
        self.assertContains(self.client.get(asset.get_absolute_url()), "Disposed — sold")
        self.act(asset, "restore", note="Sale cancelled")
        asset.refresh_from_db()
        self.assertEqual((asset.status, asset.disposal_method), ("in_store", ""))
        self.assertTrue(Income.objects.exists())  # money already recorded stays

    # ------------------------------------------------------------------ register, export, access
    def test_filters_and_excel(self):
        self.add(name="Dell laptop", purchase_cost="1000000", assigned_to=self.sara.pk)
        self.add(name="HP printer")
        get = lambda **q: [a.name for a in self.client.get(reverse("asset_list"), q).context["page"].object_list]
        self.assertEqual(get(q="dell"), ["Dell laptop"])
        self.assertEqual(get(q="sara"), ["Dell laptop"])
        self.assertEqual(get(holder="none"), ["HP printer"])
        self.assertEqual(get(status="in_use"), ["Dell laptop"])
        r = self.client.get(reverse("asset_list"), {"export": "xlsx", "holder": "none"})
        ws = load_workbook(BytesIO(r.content))["Assets"]
        self.assertEqual(ws["A4"].value, "Tag")
        self.assertEqual([ws.cell(row=5, column=c).value for c in (1, 2)], ["IT-0002", "HP printer"])
        self.assertIn("No holder", ws["A2"].value)
        full = load_workbook(BytesIO(self.client.get(reverse("asset_list"), {"export": "xlsx"}).content))
        self.assertEqual(full["By category"]["C2"].value, 1000000)

    def test_access(self):
        self.add(assigned_to=self.sara.pk)
        asset = Asset.objects.get()
        self.client.force_login(self.sara)  # no permissions: only what she holds
        self.assertEqual(self.client.get(reverse("asset_list")).status_code, 403)
        r = self.client.get(asset.get_absolute_url())
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "Record maintenance")
        self.assertContains(self.client.get(reverse("my_assets")), asset.tag)
        self.assertEqual(self.act(asset, "return", condition="good").status_code, 403)
        menu = {c["label"] for g in build_menu(self.client.get(reverse("my_assets")).wsgi_request) for c in g["children"]}
        self.assertIn("My assets", menu)
        self.assertNotIn("Asset register", menu)
        self.assertContains(self.client.get(reverse("profile"), follow=True), "Assets held")
        self.client.force_login(self.juma)
        self.assertEqual(self.client.get(asset.get_absolute_url()).status_code, 403)
        menu = {c["label"] for g in build_menu(self.client.get(reverse("profile")).wsgi_request) for c in g["children"]}
        self.assertNotIn("My assets", menu)

    def test_categories_and_delete(self):
        r = self.client.post(reverse("asset_categories"), {"name": "Vehicles", "code": "v-eh", "color": "rose",
                                                           "useful_life_years": "5"})
        self.assertRedirects(r, reverse("asset_categories"))
        veh = AssetCategory.objects.get(name="Vehicles")
        self.assertEqual(veh.code, "VEH")
        self.add(category=veh.pk)
        asset = Asset.objects.get()
        self.assertEqual(asset.tag, "VEH-0001")
        self.client.post(reverse("asset_category_delete", args=[veh.pk]))
        self.assertTrue(AssetCategory.objects.filter(pk=veh.pk).exists())  # still has assets
        self.client.post(reverse("asset_delete", args=[asset.pk]))
        self.assertFalse(Asset.objects.exists())
        self.assertFalse(AssetEvent.objects.exists())

    def test_seed_and_pages(self):
        call_command("seed_assets", stdout=StringIO())
        self.assertGreater(Asset.objects.count(), 20)
        self.assertTrue(Asset.objects.filter(status="disposed").exists())
        self.assertTrue(flow.maintenance_due().exists())
        for asset in Asset.objects.all()[:8]:
            self.assertEqual(self.client.get(asset.get_absolute_url()).status_code, 200)
        for tab in ("due", "cover", "history"):
            self.assertEqual(self.client.get(reverse("maintenance_list"), {"tab": tab}).status_code, 200)
