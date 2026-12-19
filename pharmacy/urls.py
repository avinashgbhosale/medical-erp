from django.urls import path

from pharmacy import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("billing/new", views.billing_new, name="billing-new"),
    path("api/medicines/search", views.medicine_search, name="medicine-search"),
    path("api/medicines/<int:medicine_id>/substitutes", views.medicine_substitutes, name="medicine-substitutes"),
    path("invoices/", views.invoices_list, name="invoices"),
    path("invoices/<int:pk>/", views.invoice_print, name="invoice-print"),
    path("invoices/<int:pk>/cancel", views.invoice_cancel, name="invoice-cancel"),
    path("purchases/", views.purchases_list, name="purchases"),
    path("purchases/new", views.purchase_new, name="purchase-new"),
    path("medicines/", views.medicines_list, name="medicines"),
    path("medicines/new", views.medicine_edit, name="medicine-new"),
    path("medicines/<int:pk>/edit", views.medicine_edit, name="medicine-edit"),
    path("suppliers/", views.suppliers_list, name="suppliers"),
    path("suppliers/new", views.supplier_edit, name="supplier-new"),
    path("suppliers/<int:pk>/edit", views.supplier_edit, name="supplier-edit"),
    path("customers/", views.customers_list, name="customers"),
    path("customers/new", views.customer_edit, name="customer-new"),
    path("customers/<int:pk>/edit", views.customer_edit, name="customer-edit"),
    path("settings/", views.settings_page, name="settings"),
    path("backup/", views.backup_page, name="backup"),
    path("backup/sqlite", views.backup_download, name="backup-sqlite"),
    path("backup/export.json", views.backup_export_json, name="backup-export-json"),
    path("backup/restore", views.backup_restore, name="backup-restore"),
    path("medicines/export", views.master_export, {"kind": "medicines"}, name="medicines-export"),
    path("medicines/import", views.master_import, {"kind": "medicines"}, name="medicines-import"),
    path("suppliers/export", views.master_export, {"kind": "suppliers"}, name="suppliers-export"),
    path("suppliers/import", views.master_import, {"kind": "suppliers"}, name="suppliers-import"),
    path("reports/<slug:report_name>/", views.report, name="report"),
]
