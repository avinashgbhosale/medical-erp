import json
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from pharmacy.forms import UserForm
from pharmacy.models import (
    AuditLog,
    Medicine,
    SalesInvoice,
    StoreSettings,
    get_profile,
)
from pharmacy.roles import (
    CAPABILITIES,
    CASHIER,
    OWNER,
    PHARMACIST,
    ROLES,
    STOCK_CLERK,
)
from pharmacy.services.data_transfer import export_all


def make_user(username, role=None, superuser=False, password="Initial!Password42"):
    User = get_user_model()
    if superuser:
        user = User.objects.create_superuser(username, f"{username}@example.test", password)
    else:
        user = User.objects.create_user(username, password=password)
    if role:
        user.groups.add(Group.objects.get(name=role))
    return user


class RolePermissionTests(TestCase):
    def setUp(self):
        StoreSettings.get_solo()

    def test_capability_matrix_and_anonymous_redirects(self):
        medicine = Medicine.objects.create(name="Permission API medicine")
        for role_name in ROLES:
            group = Group.objects.get(name=role_name)
            self.assertEqual(group.permissions.count(), 0)
        paths = [
            (reverse("billing-new"), "billing"),
            (reverse("invoices"), "invoices"),
            (reverse("purchases"), "purchases"),
            (reverse("purchase-new"), "purchases"),
            (reverse("medicines"), "masters"),
            (reverse("medicine-new"), "masters"),
            (reverse("suppliers"), "masters"),
            (reverse("customers"), "customers"),
            (reverse("report", args=["sales"]), "reports"),
            (reverse("settings"), "settings"),
            (reverse("backup"), "backup"),
            (reverse("users"), "users"),
            (reverse("audit"), "audit"),
        ]
        for path, _capability in paths:
            with self.subTest(anonymous_path=path):
                self.assertEqual(self.client.get(path).status_code, 302)
        for path in (
            reverse("medicine-search") + "?q=permission",
            reverse("medicine-substitutes", args=[medicine.pk]),
        ):
            self.assertEqual(self.client.get(path).status_code, 302)

        identities = [
            (OWNER, make_user("role-owner", superuser=True)),
            (PHARMACIST, make_user("role-pharmacist", role=PHARMACIST)),
            (CASHIER, make_user("role-cashier", role=CASHIER)),
            (STOCK_CLERK, make_user("role-stock", role=STOCK_CLERK)),
            (None, make_user("role-none")),
        ]
        for role, user in identities:
            self.client.force_login(user)
            for path, capability in paths:
                expected = 200 if role in CAPABILITIES[capability] else 403
                with self.subTest(role=role, path=path):
                    self.assertEqual(self.client.get(path).status_code, expected)
            api_paths = [
                reverse("medicine-search") + "?q=permission",
                reverse("medicine-substitutes", args=[medicine.pk]),
            ]
            allowed = role in CAPABILITIES["billing"] or role in CAPABILITIES["purchases"]
            for path in api_paths:
                with self.subTest(role=role, api_path=path):
                    self.assertEqual(self.client.get(path).status_code, 200 if allowed else 403)

    def test_cashier_and_owner_navigation_links_follow_capabilities(self):
        cashier = make_user("nav-cashier", role=CASHIER)
        self.client.force_login(cashier)
        cashier_page = self.client.get(reverse("dashboard"))
        self.assertEqual(cashier_page.status_code, 200)
        self.assertContains(cashier_page, "Cashier")
        for route in ("settings", "backup", "users", "audit", "purchases"):
            self.assertNotContains(cashier_page, reverse(route))

        owner = make_user("nav-owner", superuser=True)
        self.client.force_login(owner)
        owner_page = self.client.get(reverse("dashboard"))
        self.assertContains(owner_page, "Owner")
        for route in ("settings", "backup", "users", "audit", "purchases"):
            self.assertContains(owner_page, reverse(route))

    def test_cashier_cannot_sell_scheduled_medicines(self):
        call_command("seed_demo", verbosity=0)
        cashier = make_user("scheduled-cashier", role=CASHIER)
        azithral = Medicine.objects.get(name="Azithral 500 Tablet")
        batch = azithral.batches.filter(qty_units__gt=0).order_by("expiry_date").first()
        stock_before = batch.qty_units
        invoice_count = SalesInvoice.objects.count()
        self.client.force_login(cashier)
        blocked = self.client.post(
            reverse("billing-new"),
            {
                "cart_json": json.dumps(
                    {
                        "items": [{"medicine_id": azithral.pk, "qty": 1, "unit_mode": "strip"}],
                        "patient_name": "Cashier Patient",
                        "doctor_name": "Dr. Cashier",
                    }
                )
            },
        )
        self.assertContains(
            blocked,
            "Only an Owner or Pharmacist can bill Schedule H/H1/X medicines.",
        )
        self.assertEqual(SalesInvoice.objects.count(), invoice_count)
        batch.refresh_from_db()
        self.assertEqual(batch.qty_units, stock_before)

        dolo = Medicine.objects.get(name="Dolo 650 Tablet")
        otc_sale = self.client.post(
            reverse("billing-new"),
            {
                "cart_json": json.dumps(
                    {"items": [{"medicine_id": dolo.pk, "qty": 1, "unit_mode": "strip"}]}
                )
            },
        )
        self.assertEqual(otc_sale.status_code, 302)

        pharmacist = make_user("scheduled-pharmacist", role=PHARMACIST)
        self.client.force_login(pharmacist)
        allowed = self.client.post(
            reverse("billing-new"),
            {
                "cart_json": json.dumps(
                    {
                        "items": [{"medicine_id": azithral.pk, "qty": 1, "unit_mode": "strip"}],
                        "patient_name": "Test Patient",
                        "doctor_name": "Dr. Test",
                    }
                )
            },
        )
        self.assertEqual(allowed.status_code, 302)
        self.assertTrue(
            SalesInvoice.objects.filter(patient_name="Test Patient").exists()
        )

    def test_only_owner_can_cancel_invoice(self):
        call_command("seed_demo", verbosity=0)
        invoice = SalesInvoice.objects.filter(status="Final").first()
        batch = invoice.items.first().batch
        stock_before = batch.qty_units
        pharmacist = make_user("cancel-pharmacist", role=PHARMACIST)
        self.client.force_login(pharmacist)
        invoice_list = self.client.get(reverse("invoices"))
        self.assertNotContains(invoice_list, "confirm-cancel")
        denied = self.client.post(reverse("invoice-cancel", args=[invoice.pk]))
        self.assertEqual(denied.status_code, 403)
        invoice.refresh_from_db()
        batch.refresh_from_db()
        self.assertEqual(invoice.status, "Final")
        self.assertEqual(batch.qty_units, stock_before)

        owner = make_user("cancel-owner", superuser=True)
        self.client.force_login(owner)
        allowed = self.client.post(reverse("invoice-cancel", args=[invoice.pk]))
        self.assertEqual(allowed.status_code, 302)
        invoice.refresh_from_db()
        batch.refresh_from_db()
        self.assertEqual(invoice.status, "Cancelled")
        self.assertGreater(batch.qty_units, stock_before)


class UsersAndPasswordTests(TestCase):
    def setUp(self):
        StoreSettings.get_solo()
        self.owner = make_user("users-owner", superuser=True)
        self.client.force_login(self.owner)

    def user_data(self, username, role, password, active=True):
        return {
            "username": username,
            "first_name": username.title(),
            "last_name": "Test",
            "role": role,
            "active": "on" if active else "",
            "password": password,
        }

    def test_owner_creates_users_with_role_staff_flag_and_forced_password(self):
        response = self.client.post(
            reverse("user-new"),
            self.user_data("cashier1", CASHIER, "Q7!vC2#nJ5pR"),
        )
        self.assertRedirects(response, reverse("users"))
        cashier = get_user_model().objects.get(username="cashier1")
        self.assertEqual(list(cashier.groups.values_list("name", flat=True)), [CASHIER])
        self.assertFalse(cashier.is_staff)
        self.assertTrue(cashier.profile.must_change_password)
        self.assertTrue(
            AuditLog.objects.filter(
                action="user_created",
                user=self.owner,
                object_id=str(cashier.pk),
            ).exists()
        )
        created_password_event = AuditLog.objects.get(
            action="password_reset",
            object_id=str(cashier.pk),
        )
        self.assertEqual(created_password_event.details, {})
        profile = get_profile(cashier)
        profile.must_change_password = False
        profile.save(update_fields=["must_change_password"])
        response = self.client.post(
            reverse("user-edit", args=[cashier.pk]),
            self.user_data("cashier1", CASHIER, "Fresh!Password2026"),
        )
        self.assertRedirects(response, reverse("users"))
        cashier.refresh_from_db()
        self.assertTrue(get_profile(cashier).must_change_password)
        reset_event = AuditLog.objects.filter(
            action="password_reset",
            object_id=str(cashier.pk),
        ).latest("id")
        self.assertEqual(reset_event.details, {})
        response = self.client.post(
            reverse("user-edit", args=[cashier.pk]),
            self.user_data("cashier1", STOCK_CLERK, "", active=False),
        )
        self.assertRedirects(response, reverse("users"))
        cashier.refresh_from_db()
        self.assertFalse(cashier.is_active)
        update_event = AuditLog.objects.get(action="user_updated", object_id=str(cashier.pk))
        self.assertEqual(
            update_event.details,
            {"role": [CASHIER, STOCK_CLERK], "active": [True, False]},
        )
        self.assertNotIn("password", update_event.details)

        response = self.client.post(
            reverse("user-new"),
            self.user_data("owner2", OWNER, "Zq7!nB4$wP2x"),
        )
        self.assertRedirects(response, reverse("users"))
        created_owner = get_user_model().objects.get(username="owner2")
        self.assertTrue(created_owner.is_staff)
        self.assertTrue(created_owner.groups.filter(name=OWNER).exists())

    def test_owner_cannot_deactivate_or_change_own_role(self):
        response = self.client.post(
            reverse("user-edit", args=[self.owner.pk]),
            self.user_data(self.owner.username, OWNER, "", active=False),
        )
        self.assertContains(response, "You cannot deactivate your own account.")

        response = self.client.post(
            reverse("user-edit", args=[self.owner.pk]),
            self.user_data(self.owner.username, CASHIER, ""),
        )
        self.assertContains(response, "You cannot change your own role.")

    def test_last_active_owner_cannot_be_demoted_and_weak_password_is_rejected(self):
        weak = self.client.post(
            reverse("user-new"),
            self.user_data("weak-account", CASHIER, "admin123"),
        )
        self.assertEqual(weak.status_code, 200)
        self.assertFalse(get_user_model().objects.filter(username="weak-account").exists())
        self.assertIn("password", weak.context["form"].errors)

        self.owner.is_superuser = False
        self.owner.is_staff = False
        self.owner.save(update_fields=["is_superuser", "is_staff"])
        self.owner.groups.clear()
        last_owner = make_user("last-owner", role=OWNER)
        form = UserForm(
            data=self.user_data("last-owner", CASHIER, ""),
            instance=last_owner,
            request_user=self.owner,
        )
        self.assertFalse(form.is_valid())
        self.assertIn(
            "The system must have at least one active Owner.",
            form.errors["role"],
        )

    def test_forced_change_middleware_and_password_success(self):
        cashier = make_user("flagged-cashier", role=CASHIER, password="Current!Password51")
        profile = get_profile(cashier)
        profile.must_change_password = True
        profile.save(update_fields=["must_change_password"])
        self.client.force_login(cashier)
        dashboard = self.client.get(reverse("dashboard"))
        self.assertRedirects(dashboard, reverse("password-change"), fetch_redirect_response=False)

        changed = self.client.post(
            reverse("password-change"),
            {
                "old_password": "Current!Password51",
                "new_password1": "New!SecurePassword2026",
                "new_password2": "New!SecurePassword2026",
            },
        )
        self.assertRedirects(changed, reverse("dashboard"), fetch_redirect_response=False)
        profile.refresh_from_db()
        self.assertFalse(profile.must_change_password)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)
        self.assertTrue(
            AuditLog.objects.filter(action="password_changed", user=cashier).exists()
        )

    def test_login_with_default_password_sets_flag_and_password_rejects_default(self):
        user = make_user("default-password-user", role=CASHIER, password="admin123")
        self.client.logout()
        response = self.client.post(
            reverse("login"),
            {"username": user.username, "password": "admin123"},
        )
        self.assertRedirects(response, reverse("password-change"), fetch_redirect_response=False)
        self.assertTrue(get_profile(user).must_change_password)
        self.client.force_login(user)
        form = PasswordChangeForm(
            user=user,
            data={
                "old_password": "admin123",
                "new_password1": "admin123",
                "new_password2": "admin123",
            },
        )
        self.assertFalse(form.is_valid())


class AuditEventTests(TestCase):
    def setUp(self):
        StoreSettings.get_solo()
        call_command("seed_demo", verbosity=0)
        self.owner = make_user("audit-owner", superuser=True)
        self.client.force_login(self.owner)

    def test_login_success_and_failure_are_audited(self):
        user = make_user("login-audited", role=CASHIER, password="Safe!LoginPassword2026")
        self.client.logout()
        failed = self.client.post(
            reverse("login"),
            {"username": user.username, "password": "incorrect"},
        )
        self.assertEqual(failed.status_code, 200)
        failed_event = AuditLog.objects.get(action="login_failed")
        self.assertEqual(failed_event.username, user.username)

        self.client.logout()
        succeeded = self.client.post(
            reverse("login"),
            {"username": user.username, "password": "Safe!LoginPassword2026"},
        )
        self.assertEqual(succeeded.status_code, 302)
        self.assertTrue(AuditLog.objects.filter(action="login", user=user).exists())

    def test_invoice_create_and_cancel_audit_details(self):
        medicine = Medicine.objects.get(name="Dolo 650 Tablet")
        response = self.client.post(
            reverse("billing-new"),
            {
                "cart_json": json.dumps(
                    {"items": [{"medicine_id": medicine.pk, "qty": 1, "unit_mode": "strip"}]}
                )
            },
        )
        self.assertEqual(response.status_code, 302)
        invoice = SalesInvoice.objects.latest("id")
        created = AuditLog.objects.get(action="invoice_created", object_id=str(invoice.pk))
        self.assertEqual(created.details["invoice_no"], invoice.invoice_no)
        self.assertEqual(created.details["grand_total"], str(invoice.grand_total))
        self.assertEqual(created.details["line_count"], 1)
        self.assertFalse(created.details["has_scheduled_lines"])

        cancelled = self.client.post(reverse("invoice-cancel", args=[invoice.pk]))
        self.assertEqual(cancelled.status_code, 302)
        self.assertTrue(
            AuditLog.objects.filter(action="invoice_cancelled", object_id=str(invoice.pk)).exists()
        )

    def test_master_edits_and_settings_update_audit_details(self):
        medicine = Medicine.objects.get(name="Dolo 650 Tablet")
        old_mrp = str(medicine.mrp)
        response = self.client.post(
            reverse("medicine-edit", args=[medicine.pk]),
            {
                "name": medicine.name,
                "salt_composition": medicine.salt_composition,
                "manufacturer": medicine.manufacturer,
                "hsn_code": medicine.hsn_code,
                "gst_rate": medicine.gst_rate,
                "schedule": medicine.schedule,
                "pack_size": medicine.pack_size,
                "rack_location": medicine.rack_location,
                "mrp": "35.25",
                "barcode": "",
                "reorder_level": medicine.reorder_level,
                "is_active": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        medicine_event = AuditLog.objects.get(action="medicine_updated")
        self.assertEqual(medicine_event.details, {"mrp": [old_mrp, "35.25"]})

        store = StoreSettings.get_solo()
        response = self.client.post(
            reverse("settings"),
            {
                "name": "Audit Pharmacy",
                "address": store.address,
                "phone": store.phone,
                "gstin": store.gstin,
                "drug_license_no": store.drug_license_no,
                "state": store.state,
                "invoice_prefix": store.invoice_prefix,
            },
        )
        self.assertEqual(response.status_code, 302)
        settings_event = AuditLog.objects.get(action="settings_updated")
        self.assertEqual(
            settings_event.details["name"],
            ["Shree Medical & General Stores", "Audit Pharmacy"],
        )


class ImportAndRestoreAuditTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        call_command("seed_demo", verbosity=0)
        self.owner = make_user("restore-owner", superuser=True)
        self.client.force_login(self.owner)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.settings_override = override_settings(DATA_DIR=Path(self.temp_dir.name))
        self.settings_override.enable()
        self.addCleanup(self.temp_dir.cleanup)
        self.addCleanup(self.settings_override.disable)

    def test_master_import_and_restore_audit_preservation(self):
        imported_record = {
            "name": "Audit Import Medicine",
            "salt_composition": "Sample salt",
            "manufacturer": "Sample Labs",
            "hsn_code": "30049099",
            "gst_rate": 12,
            "schedule": "OTC",
            "pack_size": 10,
            "rack_location": "A-20",
            "mrp": "10.00",
            "barcode": None,
            "reorder_level": 0,
            "is_active": True,
        }
        content = json.dumps(
            {
                "format": "mederp-medicines",
                "version": 1,
                "records": [imported_record],
            }
        ).encode("utf-8")
        checked = self.client.post(
            reverse("medicines-import"),
            {
                "step": "check",
                "import_file": SimpleUploadedFile("audit-medicines.json", content),
            },
        )
        self.assertEqual(checked.status_code, 200)
        confirmed = self.client.post(
            reverse("medicines-import"),
            {
                "step": "confirm",
                "token": checked.context["token"],
                "confirm_import": "yes",
            },
        )
        self.assertEqual(confirmed.status_code, 302)
        import_event = AuditLog.objects.get(action="master_import")
        self.assertEqual(import_event.details["kind"], "medicines")
        self.assertEqual(import_event.details["filename"], "audit-medicines.json")
        self.assertEqual(import_event.details["counts"]["add"], 1)

        preserved = AuditLog.objects.create(
            username="prior-user",
            action="before_restore",
            summary="Must remain after data restore",
        )
        payload = json.dumps(export_all()).encode("utf-8")
        checked = self.client.post(
            reverse("backup-restore"),
            {
                "step": "check",
                "backup_file": SimpleUploadedFile("backup.json", payload),
            },
        )
        self.assertEqual(checked.status_code, 200)
        confirmed = self.client.post(
            reverse("backup-restore"),
            {
                "step": "confirm",
                "token": checked.context["restore_token"],
                "confirm_restore": "yes",
            },
        )
        self.assertEqual(confirmed.status_code, 302)
        self.assertTrue(AuditLog.objects.filter(pk=preserved.pk).exists())
        restored = AuditLog.objects.get(action="data_restored")
        self.assertTrue(restored.details["safety_copy"].startswith("pre-restore-"))
        self.assertEqual(set(restored.details["section_counts"]), {
            "store_settings",
            "medicines",
            "suppliers",
            "customers",
            "batches",
            "purchase_bills",
            "purchase_items",
            "sales_invoices",
            "sales_items",
            "prescription_logs",
        })


class AuditPageTests(TestCase):
    def setUp(self):
        StoreSettings.get_solo()
        self.owner = make_user("audit-page-owner", superuser=True)
        self.pharmacist = make_user("audit-page-pharmacist", role=PHARMACIST)
        AuditLog.objects.create(
            user=self.owner,
            username=self.owner.username,
            action="login",
            summary="Keep this login event",
            details={"source": "test"},
        )
        AuditLog.objects.create(
            user=self.owner,
            username=self.owner.username,
            action="settings_updated",
            summary="Do not include this settings event",
        )
        for index in range(50):
            AuditLog.objects.create(
                username="audit-page-owner",
                action="batch_event",
                summary=f"Paginated event {index}",
            )

    def test_owner_can_filter_audit_and_export_csv_but_pharmacist_cannot(self):
        self.client.force_login(self.owner)
        filtered = self.client.get(reverse("audit"), {"action": "login"})
        self.assertEqual(filtered.status_code, 200)
        self.assertContains(filtered, "Keep this login event")
        self.assertNotContains(filtered, "Do not include this settings event")
        page = self.client.get(reverse("audit"))
        self.assertEqual(len(page.context["page_obj"]), 50)
        self.assertEqual(page.context["page_obj"].paginator.num_pages, 2)

        csv_response = self.client.get(
            reverse("audit"),
            {"action": "login", "format": "csv"},
        )
        self.assertEqual(csv_response.status_code, 200)
        self.assertEqual(csv_response["Content-Disposition"], 'attachment; filename="audit-log.csv"')
        self.assertIn(b"Keep this login event", csv_response.content)
        self.assertNotIn(b"Do not include this settings event", csv_response.content)

        self.client.force_login(self.pharmacist)
        self.assertEqual(self.client.get(reverse("audit")).status_code, 403)
