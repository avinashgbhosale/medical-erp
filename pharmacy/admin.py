from django.contrib import admin

from pharmacy.models import (
    AuditLog,
    Batch,
    Customer,
    Medicine,
    PrescriptionLog,
    PurchaseBill,
    PurchaseItem,
    SalesInvoice,
    SalesItem,
    StoreSettings,
    Supplier,
)


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = (
        "timestamp",
        "username",
        "action",
        "summary",
        "object_type",
        "object_id",
        "ip_address",
    )
    list_filter = ("action", "timestamp")
    search_fields = ("username", "summary", "object_type", "object_id")
    readonly_fields = [field.name for field in AuditLog._meta.fields]

    def has_module_permission(self, request):
        return request.user.is_staff

    def has_view_permission(self, request, obj=None):
        return request.user.is_staff

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Medicine)
class MedicineAdmin(admin.ModelAdmin):
    list_display = ("name", "salt_composition", "schedule", "gst_rate", "mrp", "is_active")
    search_fields = ("name", "salt_composition", "barcode")
    list_filter = ("schedule", "gst_rate", "is_active")


@admin.register(Batch)
class BatchAdmin(admin.ModelAdmin):
    list_display = ("medicine", "batch_no", "expiry_date", "qty_units", "mrp")
    search_fields = ("medicine__name", "batch_no")
    list_filter = ("expiry_date",)


@admin.register(SalesInvoice)
class SalesInvoiceAdmin(admin.ModelAdmin):
    list_display = ("invoice_no", "date", "customer_name", "grand_total", "status")
    search_fields = ("invoice_no", "customer_name", "patient_name")
    list_filter = ("status", "date", "payment_mode")


admin.site.register(
    [
        StoreSettings,
        Supplier,
        Customer,
        PurchaseBill,
        PurchaseItem,
        SalesItem,
        PrescriptionLog,
    ]
)
