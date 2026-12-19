from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

INDIAN_STATES = (
    ("Andaman and Nicobar Islands", "35 - Andaman and Nicobar Islands"),
    ("Andhra Pradesh", "37 - Andhra Pradesh"),
    ("Arunachal Pradesh", "12 - Arunachal Pradesh"),
    ("Assam", "18 - Assam"),
    ("Bihar", "10 - Bihar"),
    ("Chandigarh", "04 - Chandigarh"),
    ("Chhattisgarh", "22 - Chhattisgarh"),
    ("Dadra and Nagar Haveli and Daman and Diu", "26 - Dadra and Nagar Haveli and Daman and Diu"),
    ("Delhi", "07 - Delhi"),
    ("Goa", "30 - Goa"),
    ("Gujarat", "24 - Gujarat"),
    ("Haryana", "06 - Haryana"),
    ("Himachal Pradesh", "02 - Himachal Pradesh"),
    ("Jammu and Kashmir", "01 - Jammu and Kashmir"),
    ("Jharkhand", "20 - Jharkhand"),
    ("Karnataka", "29 - Karnataka"),
    ("Kerala", "32 - Kerala"),
    ("Ladakh", "38 - Ladakh"),
    ("Lakshadweep", "31 - Lakshadweep"),
    ("Madhya Pradesh", "23 - Madhya Pradesh"),
    ("Maharashtra", "27 - Maharashtra"),
    ("Manipur", "14 - Manipur"),
    ("Meghalaya", "17 - Meghalaya"),
    ("Mizoram", "15 - Mizoram"),
    ("Nagaland", "13 - Nagaland"),
    ("Odisha", "21 - Odisha"),
    ("Puducherry", "34 - Puducherry"),
    ("Punjab", "03 - Punjab"),
    ("Rajasthan", "08 - Rajasthan"),
    ("Sikkim", "11 - Sikkim"),
    ("Tamil Nadu", "33 - Tamil Nadu"),
    ("Telangana", "36 - Telangana"),
    ("Tripura", "16 - Tripura"),
    ("Uttar Pradesh", "09 - Uttar Pradesh"),
    ("Uttarakhand", "05 - Uttarakhand"),
    ("West Bengal", "19 - West Bengal"),
)
GST_RATES = ((0, "0%"), (5, "5%"), (12, "12%"), (18, "18%"), (28, "28%"))
SCHEDULES = (("OTC", "OTC"), ("H", "H"), ("H1", "H1"), ("X", "X"))
MONEY_VALIDATORS = [MinValueValidator(0)]


class StoreSettings(models.Model):
    name = models.CharField(max_length=160, default="Medical Store")
    address = models.TextField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    gstin = models.CharField(max_length=15, blank=True)
    drug_license_no = models.CharField(max_length=80, blank=True)
    state = models.CharField(max_length=80, choices=INDIAN_STATES, default="Maharashtra")
    invoice_prefix = models.CharField(max_length=12, default="INV")

    class Meta:
        verbose_name = "Store settings"
        verbose_name_plural = "Store settings"

    def __str__(self):
        return self.name

    @classmethod
    def get_solo(cls):
        settings_obj, _ = cls.objects.get_or_create(pk=1)
        return settings_obj


class Medicine(models.Model):
    name = models.CharField(max_length=180, db_index=True)
    salt_composition = models.CharField(max_length=240, blank=True, db_index=True)
    manufacturer = models.CharField(max_length=160, blank=True)
    hsn_code = models.CharField(max_length=16, blank=True)
    gst_rate = models.PositiveSmallIntegerField(choices=GST_RATES, default=12)
    schedule = models.CharField(max_length=3, choices=SCHEDULES, default="OTC")
    pack_size = models.PositiveSmallIntegerField(default=10, validators=[MinValueValidator(1)])
    rack_location = models.CharField(max_length=80, blank=True)
    mrp = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=MONEY_VALIDATORS)
    barcode = models.CharField(max_length=80, unique=True, null=True, blank=True)
    reorder_level = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.barcode:
            self.barcode = None
        super().save(*args, **kwargs)

    @property
    def stock_units(self):
        return sum(batch.qty_units for batch in self.batches.all())

    @property
    def saleable_stock_units(self):
        today = timezone.localdate()
        return sum(
            self.batches.filter(expiry_date__gte=today).values_list("qty_units", flat=True)
        )

    @property
    def stock_strips(self):
        return self.stock_units // self.pack_size

    @property
    def loose_units(self):
        return self.stock_units % self.pack_size


class Supplier(models.Model):
    name = models.CharField(max_length=180)
    gstin = models.CharField(max_length=15)
    phone = models.CharField(max_length=30)
    address = models.TextField()
    state = models.CharField(max_length=80, choices=INDIAN_STATES)
    drug_license_no = models.CharField(max_length=80)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Customer(models.Model):
    name = models.CharField(max_length=180)
    phone = models.CharField(max_length=30)
    gstin = models.CharField(max_length=15, blank=True)
    address = models.TextField()
    state = models.CharField(max_length=80, choices=INDIAN_STATES)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Batch(models.Model):
    medicine = models.ForeignKey(Medicine, on_delete=models.CASCADE, related_name="batches")
    batch_no = models.CharField(max_length=80)
    expiry_date = models.DateField()
    mrp = models.DecimalField(max_digits=12, decimal_places=2, validators=MONEY_VALIDATORS)
    purchase_rate = models.DecimalField(max_digits=12, decimal_places=2, validators=MONEY_VALIDATORS)
    qty_units = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["expiry_date", "batch_no"]
        constraints = [
            models.UniqueConstraint(fields=["medicine", "batch_no"], name="unique_medicine_batch")
        ]

    def __str__(self):
        return f"{self.medicine.name} · {self.batch_no}"

    @property
    def stock_strips(self):
        return self.qty_units // self.medicine.pack_size

    @property
    def loose_units(self):
        return self.qty_units % self.medicine.pack_size


class PurchaseBill(models.Model):
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="bills")
    bill_no = models.CharField(max_length=80)
    bill_date = models.DateField(default=timezone.localdate)
    is_interstate = models.BooleanField(default=False)
    taxable = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    cgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    sgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    igst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    grand_total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-bill_date", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["supplier", "bill_no"], name="unique_supplier_bill")
        ]

    def __str__(self):
        return f"{self.supplier} · {self.bill_no}"


class PurchaseItem(models.Model):
    bill = models.ForeignKey(PurchaseBill, on_delete=models.CASCADE, related_name="items")
    medicine = models.ForeignKey(Medicine, on_delete=models.PROTECT)
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name="purchase_items")
    qty_strips = models.PositiveIntegerField()
    free_strips = models.PositiveIntegerField(default=0)
    purchase_rate = models.DecimalField(max_digits=12, decimal_places=2)
    mrp = models.DecimalField(max_digits=12, decimal_places=2)
    gst_rate = models.PositiveSmallIntegerField(choices=GST_RATES)
    discount_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    taxable = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    cgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    sgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    igst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=14, decimal_places=2, default=0)


class SalesInvoice(models.Model):
    PAYMENT_MODES = (
        ("Cash", "Cash"),
        ("UPI", "UPI"),
        ("Card", "Card"),
        ("Credit", "Credit"),
    )
    STATUS = (("Final", "Final"), ("Cancelled", "Cancelled"))

    invoice_no = models.CharField(max_length=40, unique=True)
    date = models.DateField(default=timezone.localdate, db_index=True)
    customer = models.ForeignKey(
        Customer, null=True, blank=True, on_delete=models.SET_NULL, related_name="invoices"
    )
    customer_name = models.CharField(max_length=180, default="Walk-in Customer")
    customer_phone = models.CharField(max_length=30, blank=True)
    patient_name = models.CharField(max_length=180, blank=True)
    patient_phone = models.CharField(max_length=30, blank=True)
    doctor_name = models.CharField(max_length=180, blank=True)
    doctor_reg_no = models.CharField(max_length=80, blank=True)
    is_interstate = models.BooleanField(default=False)
    payment_mode = models.CharField(max_length=8, choices=PAYMENT_MODES, default="Cash")
    gross = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    discount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    taxable = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    cgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    sgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    igst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    round_off = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    grand_total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    status = models.CharField(max_length=10, choices=STATUS, default="Final", db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-id"]

    def __str__(self):
        return self.invoice_no


class SalesItem(models.Model):
    UNIT_MODES = (("strip", "Strip"), ("tablet", "Tablet"))

    invoice = models.ForeignKey(SalesInvoice, on_delete=models.CASCADE, related_name="items")
    medicine = models.ForeignKey(Medicine, on_delete=models.PROTECT)
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name="sales_items")
    hsn_code = models.CharField(max_length=16, blank=True)
    unit_mode = models.CharField(max_length=8, choices=UNIT_MODES)
    qty = models.DecimalField(max_digits=12, decimal_places=3)
    qty_units = models.PositiveIntegerField()
    mrp = models.DecimalField(max_digits=12, decimal_places=2)
    gst_rate = models.PositiveSmallIntegerField(choices=GST_RATES)
    discount_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    taxable = models.DecimalField(max_digits=14, decimal_places=2)
    cgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    sgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    igst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    net = models.DecimalField(max_digits=14, decimal_places=2)

    def __str__(self):
        return f"{self.invoice.invoice_no} · {self.medicine.name}"


class PrescriptionLog(models.Model):
    date = models.DateField(default=timezone.localdate)
    invoice = models.ForeignKey(
        SalesInvoice, on_delete=models.CASCADE, related_name="prescription_logs"
    )
    schedule = models.CharField(max_length=3, choices=SCHEDULES)
    patient_name = models.CharField(max_length=180)
    patient_phone = models.CharField(max_length=30, blank=True)
    doctor_name = models.CharField(max_length=180)
    doctor_reg_no = models.CharField(max_length=80, blank=True)
    medicine = models.ForeignKey(Medicine, on_delete=models.PROTECT)
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT)
    expiry_date = models.DateField()
    qty_units = models.PositiveIntegerField()

    class Meta:
        ordering = ["-date", "-id"]

    def __str__(self):
        return f"{self.invoice.invoice_no} · {self.medicine.name}"


class UserProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="profile",
    )
    must_change_password = models.BooleanField(default=False)

    def __str__(self):
        return self.user.get_username()


def get_profile(user):
    profile, _ = UserProfile.objects.get_or_create(user=user)
    return profile


class AuditLog(models.Model):
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    username = models.CharField(max_length=150, blank=True)
    action = models.CharField(max_length=40, db_index=True)
    object_type = models.CharField(max_length=60, blank=True)
    object_id = models.CharField(max_length=60, blank=True)
    summary = models.CharField(max_length=255)
    details = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ["-timestamp", "-id"]

    def __str__(self):
        return f"{self.timestamp} · {self.action} · {self.username}"
